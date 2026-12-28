"""Launch-time coordination with macOS Roblox bootstrappers."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer

from fleasion.utils import log_buffer
from fleasion.utils.macos.desktop import (
    FROSTSTRAP_MOD_BACKUP_DIR,
    FROSTSTRAP_VERSIONS_DIR,
    appleblox_data_dir,
    find_bootstrapper_restore_resource_dirs,
    is_roblox_running,
)
from fleasion.utils.threading import run_in_thread

from .fflag_manager import CLIENT_SETTINGS_REL

if TYPE_CHECKING:
    from pathlib import Path

    from .manager import ModificationManager


type VoidCallback = Callable[[], object]


def _invoke_custom_fflag(callback: VoidCallback, *, failure_message: str) -> None:
    try:
        callback()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
        log_buffer.log('CustomFFlags', f'{failure_message}: {exc}')


_SETTINGS_POLL_INTERVAL_MS = 25
_TOPOLOGY_POLL_INTERVAL_MS = 500
_LAUNCH_GUARD_TIMEOUT_SECONDS = 30.0
_POST_LAUNCH_GUARD_SECONDS = 1.0


class MacBootstrapperBridge(QObject):
    """Keep Fleasion state authoritative across bootstrapper launch rewrites.

    AppleBlox deletes and recreates ``Contents/MacOS/ClientSettings`` immediately
    before starting Roblox. A native directory watcher normally catches that
    rewrite; the short stat poll is a fallback for coalesced FSEvents and must
    run before Roblox consumes early-startup allowlisted flags.

    The slower topology poll tracks transient AppleBlox and Froststrap Resources
    backups so Fleasion modifications are mirrored into files those
    bootstrappers can later restore.
    """

    def __init__(
        self,
        modification_manager: ModificationManager,
        parent: QObject | None = None,
        custom_fflag_seed: VoidCallback | None = None,
        custom_fflag_prepare: VoidCallback | None = None,
    ) -> None:
        super().__init__(parent)
        self._manager: ModificationManager = modification_manager
        self._custom_fflag_seed: VoidCallback | None = custom_fflag_seed
        self._custom_fflag_prepare: VoidCallback | None = custom_fflag_prepare
        self._stopped = False
        self._settings_signatures: dict[Path, tuple[int, int] | None] = {}
        self._restore_signature: tuple[str, ...] = ()
        self._topology_refresh_lock = threading.Lock()
        self._managed_reapply_lock = threading.Lock()
        self._settings_signatures_lock = threading.Lock()
        self._launch_guard_deadline = 0.0
        self._player_seen_at = 0.0
        self._managed_signatures: dict[Path, tuple[int, int] | None] = {}
        self._managed_reapply_passes = 0
        self._internal_reapply_active = False

        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_directory_changed)

        self._settings_timer = QTimer(self)
        self._settings_timer.setInterval(_SETTINGS_POLL_INTERVAL_MS)
        self._settings_timer.timeout.connect(self._reconcile_launch_settings)

        self._topology_timer = QTimer(self)
        self._topology_timer.setInterval(_TOPOLOGY_POLL_INTERVAL_MS)
        self._topology_timer.timeout.connect(self._reconcile_topology)

        self._launch_guard_timer = QTimer(self)
        self._launch_guard_timer.setInterval(_SETTINGS_POLL_INTERVAL_MS)
        self._launch_guard_timer.timeout.connect(self._reconcile_managed_files)

        self._sync_watches()
        self._settings_timer.start()
        self._topology_timer.start()
        QTimer.singleShot(0, self._reconcile_launch_settings)
        QTimer.singleShot(0, self._reconcile_topology)

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._settings_timer.stop()
        self._topology_timer.stop()
        self._launch_guard_timer.stop()
        watched = self._watcher.directories()
        if watched:
            self._watcher.removePaths(watched)

    def _live_macos_directories(self) -> list[Path]:
        directories: list[Path] = []
        for resource_dir in self._manager.roblox_dirs:
            if not (
                resource_dir.name == 'Resources'
                and resource_dir.parent.name == 'Contents'
                and resource_dir.parent.parent.suffix == '.app'
            ):
                continue
            macos_dir = resource_dir.parent / 'MacOS'
            if macos_dir.is_dir():
                directories.append(macos_dir)
        return directories

    def _settings_targets(self) -> list[Path]:
        return [macos_dir / CLIENT_SETTINGS_REL for macos_dir in self._live_macos_directories()]

    def _directories_to_watch(self) -> set[str]:
        candidates: set[Path] = set(self._live_macos_directories())
        for macos_dir in self._live_macos_directories():
            settings_dir = macos_dir / CLIENT_SETTINGS_REL.parent
            if settings_dir.is_dir():
                candidates.add(settings_dir)

        # Watching the nearest existing ancestors makes newly created/deleted
        # version and restore directories visible without persisting them.
        appleblox_root = appleblox_data_dir()
        for path in (
            appleblox_root,
            appleblox_root / 'cache',
            appleblox_root / 'cache' / 'mods',
            FROSTSTRAP_VERSIONS_DIR,
            FROSTSTRAP_MOD_BACKUP_DIR,
        ):
            if path.is_dir():
                candidates.add(path)
        return {str(path) for path in candidates}

    def _sync_watches(self) -> None:
        desired = self._directories_to_watch()
        current = set(self._watcher.directories())
        if removed := sorted(current - desired):
            self._watcher.removePaths(removed)
        if added := sorted(desired - current):
            self._watcher.addPaths(added)

    def _on_directory_changed(self, _path: str = '') -> None:
        if self._stopped:
            return
        # Run immediately, then again after AppleBlox's asynchronous
        # remove/create/write sequence has had a chance to finish.
        self._sync_watches()
        self._reconcile_launch_settings()
        QTimer.singleShot(10, self._reconcile_launch_settings)
        QTimer.singleShot(50, self._reconcile_launch_settings)
        QTimer.singleShot(100, self._reconcile_topology)

    @staticmethod
    def _file_signature(path: Path) -> tuple[int, int] | None:
        try:
            stat_result = path.stat()
        except OSError:
            return None
        return stat_result.st_mtime_ns, stat_result.st_size

    def _reconcile_launch_settings(self) -> None:
        if self._stopped:
            return

        targets = self._settings_targets()
        target_set = set(targets)
        for stale in set(self._settings_signatures) - target_set:
            self._settings_signatures.pop(stale, None)

        changed = False
        launch_rewrite = False
        with self._settings_signatures_lock:
            for stale in set(self._settings_signatures) - target_set:
                self._settings_signatures.pop(stale, None)
            if self._internal_reapply_active:
                return
            for target in targets:
                signature = self._file_signature(target)
                was_known = target in self._settings_signatures
                if self._settings_signatures.get(target) != signature:
                    self._settings_signatures[target] = signature
                    changed = changed or signature is not None
                    launch_rewrite = launch_rewrite or (was_known and signature is not None)

        if changed:
            updated = self._manager.reassert_macos_bootstrapper_fast_flags()
            launch_rewrite = launch_rewrite or bool(updated)
            # Atomic replacement changes the signature once more. Record the
            # resulting state now so the fallback poll does not do extra work.
            with self._settings_signatures_lock:
                for target in targets:
                    self._settings_signatures[target] = self._file_signature(target)
            self._sync_watches()
            if launch_rewrite:
                if callable(self._custom_fflag_prepare):
                    _invoke_custom_fflag(
                        self._custom_fflag_prepare,
                        failure_message='Failed to arm a fresh response after bootstrapper rewrite',
                    )
                self._start_launch_guard()

    @staticmethod
    def _path_signatures(paths: list[Path]) -> dict[Path, tuple[int, int] | None]:
        return {path: MacBootstrapperBridge._file_signature(path) for path in paths}

    def _start_launch_guard(self) -> None:
        """Guard managed Resources while AppleBlox runs its pre-launch mod pass."""
        self._launch_guard_deadline = time.monotonic() + _LAUNCH_GUARD_TIMEOUT_SECONDS
        self._player_seen_at = time.monotonic() if is_roblox_running() else 0.0
        self._managed_signatures = self._path_signatures(self._manager.managed_resource_paths())
        # Two passes avoid accepting an AppleBlox write that races between a
        # Fleasion write and the signature captured at the end of that pass.
        self._managed_reapply_passes = max(self._managed_reapply_passes, 2)
        if not self._launch_guard_timer.isActive():
            self._launch_guard_timer.start()
        if not self._managed_reapply_lock.locked():
            self._trigger_managed_reapply()

    def _reconcile_managed_files(self) -> None:
        if self._stopped:
            return

        now = time.monotonic()
        if now >= self._launch_guard_deadline:
            self._launch_guard_timer.stop()
            return

        if is_roblox_running():
            if not self._player_seen_at:
                self._player_seen_at = now
            elif (
                now - self._player_seen_at >= _POST_LAUNCH_GUARD_SECONDS
                and self._managed_reapply_passes <= 0
                and not self._managed_reapply_lock.locked()
            ):
                self._launch_guard_timer.stop()
                return

        # Files change while Fleasion writes them, which is not a bootstrapper's work.
        # The running pass finds out itself whether another one is needed
        if self._managed_reapply_lock.locked():
            return

        current = self._path_signatures(self._manager.managed_resource_paths())
        if current != self._managed_signatures:
            self._managed_reapply_passes = max(self._managed_reapply_passes, 2)
        if self._managed_reapply_passes > 0:
            self._trigger_managed_reapply()

    @run_in_thread
    def _trigger_managed_reapply(self) -> None:
        if not self._managed_reapply_lock.acquire(blocking=False):
            return
        try:
            with self._settings_signatures_lock:
                self._internal_reapply_active = True
            before = self._path_signatures(self._manager.managed_resource_paths())
            self._manager.reapply_all()
            if callable(self._custom_fflag_seed):
                _invoke_custom_fflag(
                    self._custom_fflag_seed,
                    failure_message='Failed to re-seed custom FastFlags after bootstrapper rewrite',
                )
            after = self._path_signatures(self._manager.managed_resource_paths())
            self._managed_signatures = after

            # Unchanged files are not rewritten, so only a pass that changed nothing
            # shows that no bootstrapper write slipped in behind it
            remaining = max(self._managed_reapply_passes - 1, 0)
            self._managed_reapply_passes = remaining if before == after else max(remaining, 1)
        finally:
            targets = self._settings_targets()
            with self._settings_signatures_lock:
                self._settings_signatures = self._path_signatures(targets)
                self._internal_reapply_active = False
            self._managed_reapply_lock.release()

    def _reconcile_topology(self) -> None:
        if self._stopped:
            return
        signature = tuple(
            sorted(str(path.resolve()) for path in find_bootstrapper_restore_resource_dirs())
        )
        if signature == self._restore_signature:
            return
        self._restore_signature = signature
        self._refresh_manager_topology()

    @run_in_thread
    def _refresh_manager_topology(self) -> None:
        if not self._topology_refresh_lock.acquire(blocking=False):
            return
        try:
            changed = self._manager.refresh_roblox_dirs(reapply_if_changed=True)
            if changed:
                log_buffer.log(
                    'Modifications',
                    'Synchronized macOS bootstrapper restore snapshots',
                )
        finally:
            self._topology_refresh_lock.release()
