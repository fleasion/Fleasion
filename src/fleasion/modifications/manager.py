"""ModificationManager — core eager-apply, stash & restore engine.

Owns the concept of a *modification entry*: each entry maps a target
path inside the Roblox directory to a source file (local, asset ID, or
bundled).  Files are written eagerly (immediately), and originals are
stashed so they can be restored on exit / shutdown.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import ntpath
import os
import re
import shlex
import shutil
import stat
import sys
import threading
import time
import uuid
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol, Self, TypedDict, cast
from urllib.error import URLError
from urllib.parse import urlparse
lazy import winreg  # pyright: ignore[reportMissingModuleSource]

from PySide6.QtCore import QObject, Signal

from fleasion.config.json_files import load_json_file, set_unreadable_file_aside, write_json
from fleasion.utils import (
    CONFIG_DIR,
    LOCAL_APPDATA,
    MOD_CACHE_DIR,
    MOD_ORIGINALS_DIR,
    MODIFICATIONS_JSON,
    ROBLOX_PROCESS,
    format_count,
    get_roblox_player_exe_path,
    log_buffer,
)
from fleasion.utils.roblox.install_dirs import (
    is_roblox_studio_resource_dir,
    load_saved_roblox_dirs,
    save_saved_roblox_dirs,
)
from fleasion.utils.threading import run_in_thread
lazy from fleasion.utils.linux import desktop as platform_linux
lazy from fleasion.utils.macos import desktop as platform_macos
lazy from fleasion.utils.net.http import http_get
lazy from fleasion.utils.roblox import auth as roblox_auth
lazy from libfleasion import mesh, texture

from .fflag_manager import (
    APPLEBLOX_CLIENT_SETTINGS_REL,
    CLIENT_SETTINGS_REL,
    SOBER_CONFIG_BACKUP_REL,
    FastFlagManager,
    client_settings_paths_for_resource_dir,
)
from .font_utils import (
    CUSTOM_FONT_REL,
    FAMILIES_REL,
    GENERATED_FAMILIES_MARKER_REL,
    GENERATED_FONT_MARKER_REL,
    apply_custom_font,
    restore_font_families,
    validate_font_bytes,
)
from .global_settings_manager import (
    GlobalSettingsManager,
)
from .originals import OriginalFile, is_write_refusal, recorded_originals
from .platform_targets import (
    canonical_target_path,
    client_version_of,
    content_prefixed_resource_root,
    read_current_platform_original_asset,
    read_current_platform_original_directory,
    target_path_for_resource_dir,
)
from .stash_paths import migrate_legacy_windows_stashes, resource_stash_dir

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from fleasion.modifications.types import (
        FastFlagSettings as _FastFlagSettings,
        ModificationEntry as _ModificationEntry,
        NewModificationEntry as _NewModificationEntry,
    )
    from fleasion.utils.formats.json_types import JsonValue


class _ExceptionBoundary:
    """Suppress ordinary exceptions while preserving BaseException behavior."""

    def __init__(self, on_exception: Callable[[Exception], None]) -> None:
        self._on_exception = on_exception
        self.failed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object,
    ) -> bool:
        if not isinstance(exc, Exception):
            return False
        self.failed = True
        self._on_exception(exc)
        return True


# Paths

READ_ONLY_STATE_FILE = CONFIG_DIR / 'read_only_modes.json'

_SAVE_LOCK: Final = threading.Lock()
"""Held while saving, so an older save can't finish after a newer one."""

_READ_ATTEMPTS: Final = 5
_READ_RETRY_SECONDS: Final = 0.05
"""How long to wait before reading the saved modifications again, as a lock can be brief."""

_NOT_MODIFICATIONS: Final = frozenset(
    {
        CLIENT_SETTINGS_REL,
        APPLEBLOX_CLIENT_SETTINGS_REL,
        SOBER_CONFIG_BACKUP_REL,
        GENERATED_FONT_MARKER_REL,
        GENERATED_FAMILIES_MARKER_REL,
    }
)
"""Files kept with an install's originals that aren't the original of a modification."""


class _GlobalSettings(TypedDict, total=False):
    framerate_cap: int | str | None


class _ModificationData(TypedDict):
    entries: list[_ModificationEntry]
    fast_flags_enabled: bool
    fast_flags: _FastFlagSettings
    global_settings: _GlobalSettings


class _CacheScraperLike(Protocol):
    def get_roblosecurity(self, *, wait: bool = False) -> str | None: ...

    def fetch_asset_with_place_id_retry(
        self,
        asset_id: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[bytes | None, int | None]: ...


class _FastFlagManagerLike(Protocol):
    def write(self, settings: _FastFlagSettings) -> set[Path]: ...

    def restore(self) -> None: ...

    def reassert_macos_bootstrapper_flags(self, settings: _FastFlagSettings) -> int: ...

    def update_roblox_dirs(self, roblox_dirs: list[Path]) -> None: ...


def normalise_target_path(target_path: str | Path) -> Path:
    """Return a safe relative target path using platform path separators.

    Built-in modification entries are stored with Windows-style backslashes.
    On POSIX, pathlib treats those as literal filename characters, so normalize
    before joining with a Roblox resource directory or stash directory.
    """
    text = str(target_path or '').strip()
    if not text:
        msg = 'Target path is empty'
        raise ValueError(msg)
    text = text.replace('\\', '/')
    drive, _tail = ntpath.splitdrive(text)
    if drive or text.startswith('/'):
        msg = 'Target path must be relative to the Roblox resources directory'
        raise ValueError(msg)
    parts = [part for part in text.split('/') if part and part != '.']
    if not parts:
        msg = 'Target path is empty'
        raise ValueError(msg)
    if any(part == '..' for part in parts):
        msg = 'Target path cannot contain ".." segments'
        raise ValueError(msg)
    return Path(*parts)


def target_path_for_roblox_dir(target_path: str | Path, roblox_dir: Path) -> Path:
    """Return a safe target path relative to one client resource root."""
    return normalise_target_path(target_path_for_resource_dir(target_path, roblox_dir))


def _font_helper_dirs(roblox_dirs: Iterable[Path]) -> list[Path]:
    """Adapt root-aware directories for legacy ``content/...`` font helpers."""
    result: list[Path] = []
    seen: set[str] = set()
    for roblox_dir in roblox_dirs:
        root = content_prefixed_resource_root(roblox_dir)
        try:
            key = str(root.resolve()).casefold()
        except OSError:
            key = str(root).casefold()
        if key not in seen:
            seen.add(key)
            result.append(root)
    return result


def _clear_read_only(path: Path) -> None:
    """Clear a file's read-only bit before Fleasion writes/restores it."""
    if not path.exists():
        return
    try:
        mode = path.stat().st_mode
        if mode & stat.S_IWRITE:
            return
        path.chmod(mode | stat.S_IWRITE)
    except OSError:
        pass


def _set_read_only(path: Path) -> None:
    """Set a file's read-only bit without changing other mode bits."""
    if not path.is_file():
        return
    try:
        mode = path.stat().st_mode
        if not (mode & stat.S_IWRITE):
            return
        path.chmod(mode & ~stat.S_IWRITE)
    except OSError:
        pass


def _instance_attr(obj: object, name: str, default: object = None) -> Any:
    """Read attributes safely on partially initialized QObject test doubles."""
    try:
        return getattr(obj, name)
    except AttributeError, RuntimeError:
        return default


# Roblox directory discovery  (mirrors proxy/master.py::_find_roblox_dirs)


def _find_roblox_dirs() -> list[Path]:
    """Locate Roblox resource directories that can receive file modifications."""
    if sys.platform == 'darwin' or sys.platform.startswith('linux'):
        found: list[Path] = []
        seen: set[str] = set()

        def _add_non_windows(path: Path) -> None:
            if '\x00' in str(path) or is_roblox_studio_resource_dir(path):
                return
            try:
                key = str(path.resolve()).lower()
            except OSError, ValueError:
                key = str(path).lower()
            if key in seen:
                return
            seen.add(key)
            found.append(path)

        resource_dirs = (
            platform_macos.find_roblox_resource_dirs(include_studio=False)
            if sys.platform == 'darwin'
            else platform_linux.find_roblox_resource_dirs(include_studio=False)
        )
        for roblox_dir in resource_dirs:
            _add_non_windows(roblox_dir)
        for cached_dir in load_saved_roblox_dirs():
            _add_non_windows(cached_dir)
        save_saved_roblox_dirs(found)
        if sys.platform == 'darwin':
            # Bootstrapper snapshots are transient mirrors, not installations:
            # manage them while present, but never persist them as Roblox dirs.
            for backup_dir in platform_macos.find_bootstrapper_restore_resource_dirs():
                _add_non_windows(backup_dir)
        return found

    found: list[Path] = []
    seen: set[str] = set()

    def _add(path: Path) -> bool:
        if '\x00' in str(path) or is_roblox_studio_resource_dir(path):
            return False
        key = str(path)
        if key not in seen:
            found.append(path)
            seen.add(key)
            return True
        return False

    def _extract_exe_from_command(command: str) -> Path | None:
        command = (command or '').replace('\x00', '').strip()
        if not command:
            return None
        match = re.match(r'(.+?\.exe)(?:["\s]|$)', command, re.IGNORECASE)
        if match:
            exe_path = match.group(1).strip('"')
        else:
            try:
                parts = shlex.split(command, posix=False)
            except ValueError:
                parts = []
            exe_path = parts[0].strip('"') if parts else command.split()[0]
        if not exe_path:
            return None
        return Path(exe_path)

    def _scan_for_exe(root: Path, max_depth: int) -> list[Path]:
        results: list[Path] = []

        def _has_player(path: Path) -> bool:
            try:
                is_file = vars(os.path)['isfile']
                return bool(is_file(str(path / ROBLOX_PROCESS)))
            except OSError, ValueError:
                return False

        try:
            root_is_dir = root.is_dir()
        except OSError, ValueError:
            return results
        if root_is_dir and _has_player(root):
            results.append(root)

        def _visit_entry(entry: os.DirEntry[str], depth: int) -> None:
            if not entry.is_dir():
                return
            entry_path = Path(entry.path)
            if _has_player(entry_path):
                results.append(entry_path)
            if depth < max_depth:
                _recurse(entry_path, depth + 1)

        def _recurse(p: Path, depth: int) -> None:
            try:
                for entry in os.scandir(p):
                    _visit_entry(entry, depth)
            except OSError, ValueError:
                pass

        if root_is_dir:
            _recurse(root, 1)
        return results

    def _registry_subkey_names(key: winreg.HKEYType) -> Iterable[str]:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(key, index)
            except OSError:
                return
            index += 1
            if '\x00' not in name:
                yield name

    def _registry_player_path(key: winreg.HKEYType) -> Path | None:
        try:
            value, value_type = winreg.QueryValueEx(key, 'PlayerPath')
        except OSError, ValueError:
            return None
        if value_type != winreg.REG_SZ or not value:
            return None
        player_path = Path(cast('str', value).replace('\x00', '').strip())
        if player_path.name.lower() == ROBLOX_PROCESS.lower():
            player_path = player_path.parent
        return player_path

    def _add_registry_player_path(key: winreg.HKEYType) -> None:
        player_path = _registry_player_path(key)
        if player_path is None:
            return
        try:
            is_file = vars(os.path)['isfile']
            has_player = bool(is_file(str(player_path / ROBLOX_PROCESS)))
        except OSError, ValueError:
            return
        if has_player:
            _add(player_path)
            return
        for directory in _scan_for_exe(player_path, 1):
            _add(directory)

    def _visit_registry_child(parent: winreg.HKEYType, name: str) -> None:
        try:
            with winreg.OpenKey(parent, name) as key:
                _add_registry_player_path(key)
        except OSError, ValueError:
            pass

    def _visit_registry_parent(parent: winreg.HKEYType, name: str) -> None:
        try:
            with winreg.OpenKey(parent, name) as key:
                _add_registry_player_path(key)
                for child_name in _registry_subkey_names(key):
                    _visit_registry_child(key, child_name)
        except OSError, ValueError:
            pass

    # 1. Registry: HKCU\Software — two levels for "PlayerPath"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software') as hkey:
            for name in _registry_subkey_names(hkey):
                _visit_registry_parent(hkey, name)
    except OSError, ValueError:
        pass

    # 2. MS Store: C:\XboxGames\Roblox
    xbox = Path('C:/XboxGames/Roblox')
    for d in _scan_for_exe(xbox, 2):
        _add(d)

    # 3. Active Roblox — HKCU\...\roblox-player\open\command
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Classes\roblox-player\shell\open\command',
        ) as key:
            val, _ = winreg.QueryValueEx(key, '')
            exe_path = _extract_exe_from_command(cast('str', val))
            if exe_path is not None:
                for d in _scan_for_exe(exe_path.parent, 2):
                    _add(d)
    except OSError, ValueError:
        pass

    # 4. Program Files (x86) Roblox installs
    program_files_versions = Path(r'C:\Program Files (x86)\Roblox\Versions')
    for d in _scan_for_exe(program_files_versions, 2):
        _add(d)

    # 5. %LocalAppData%\Roblox\Versions
    local_versions = LOCAL_APPDATA / 'Roblox' / 'Versions'
    for d in _scan_for_exe(local_versions, 1):
        _add(d)

    # 6. Live running Roblox Player install directory
    running_player = get_roblox_player_exe_path()
    if running_player is not None:
        _add(running_player.parent)

    for cached_dir in load_saved_roblox_dirs():
        _add(cached_dir)

    save_saved_roblox_dirs(found)

    return found


# Bundled asset resolver


def _bundled_path(name: str) -> Path:
    """Resolve a bundled asset filename to an absolute path."""
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass is None:
            base = Path(__file__).parent / 'bundled'
        else:
            base = Path(meipass) / 'fleasion' / 'modifications' / 'bundled'
    else:
        base = Path(__file__).parent / 'bundled'
    return base / name


# PendingModificationsQueue


class PendingModificationsQueue:
    """Stores pending FFlag and framerate modifications to apply later.

    When Roblox Player is running, changes are queued instead of applied immediately.
    When Roblox exits, all queued changes are applied at once.
    """

    def __init__(self, save_fast_flags: Callable[[_FastFlagSettings], None]) -> None:
        self._save_fast_flags = save_fast_flags
        self._pending_fast_flags: _FastFlagSettings | None = None
        self._pending_framerate_cap: int | None = None
        self._lock = threading.Lock()

    def enqueue_fast_flags(self, settings: _FastFlagSettings) -> None:
        """Save a fast-flags update now, and queue writing it to Roblox."""
        with self._lock:
            self._pending_fast_flags = settings

        # Fleasion may close before Roblox does
        self._save_fast_flags(settings)

    def enqueue_framerate_cap(self, value: int) -> None:
        """Queue a framerate cap update to be applied later."""
        with self._lock:
            self._pending_framerate_cap = value

    def has_pending(self) -> bool:
        """Check if there are any pending modifications."""
        with self._lock:
            return self._pending_fast_flags is not None or self._pending_framerate_cap is not None

    def get_pending(self) -> tuple[_FastFlagSettings | None, int | None]:
        """Get and clear all pending modifications."""
        with self._lock:
            flags = self._pending_fast_flags
            framerate = self._pending_framerate_cap
            self._pending_fast_flags = None
            self._pending_framerate_cap = None
            return flags, framerate

    def clear(self) -> None:
        """Clear all pending modifications."""
        with self._lock:
            self._pending_fast_flags = None
            self._pending_framerate_cap = None


# ModificationManager


class ModificationManager(QObject):
    """Core engine for modification entries: eager-write, stash, restore."""

    entry_status_changed = Signal(str, str, str)  # (entry_id, status, error_msg)
    apply_started = Signal(str)  # entry_id
    apply_finished = Signal(str)  # entry_id
    restore_finished = Signal()

    saved_file_unreadable = False
    """Whether the saved modifications couldn't be read when Fleasion started."""

    _saved_data_unread = False
    """Whether the saved file holds modifications that are still to be read."""

    _restores = 0
    """How often everything was restored, so a reapply can tell that it came before one."""

    def __init__(
        self,
        cache_scraper: _CacheScraperLike | None = None,
        *,
        read_only_lock_enabled: bool = False,
    ) -> None:
        super().__init__()
        self._cache_scraper = cache_scraper
        self._roblox_dirs: list[Path] = _find_roblox_dirs()
        self._stash_dir = MOD_ORIGINALS_DIR

        log_buffer.log(
            'Modifications',
            f'Discovered {format_count(self._roblox_dirs, "Roblox dir")}',
        )

        # Ensure directories exist
        MOD_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self._stash_dir.mkdir(parents=True, exist_ok=True)
        self._migrate_legacy_macos_stash()
        migrate_legacy_windows_stashes(self._stash_dir, self._roblox_dirs)

        # Lock that serialises all file-system writes/restores.  Prevents
        # a background apply thread from writing to dst after the main thread
        # has already restored the original (Apply → Reset race condition).
        self._fs_lock = threading.Lock()
        self._read_only_lock_enabled = bool(read_only_lock_enabled)
        self._read_only_state_file = READ_ONLY_STATE_FILE
        self._read_only_original_modes = self._load_read_only_original_modes()
        self._read_only_extra_paths: set[Path] = set()
        self._permission_denied_lock = threading.Lock()
        self._permission_denied_dirs: set[Path] = set()
        self._sign_in_wait_lock = threading.Lock()

        # Load persisted data
        self._data: _ModificationData = self._load_json()
        if self._migrate_target_paths_for_current_platform():
            self._save_json()

        # FastFlagManager
        self.fflag_manager = cast(
            '_FastFlagManagerLike', FastFlagManager(self._roblox_dirs, self._stash_dir)
        )

        # GlobalSettingsManager (for Roblox GlobalBasicSettings_13.xml)
        self.global_settings_manager = GlobalSettingsManager(self._stash_dir)

        # Queue for pending modifications when Roblox is running
        self.pending_modifications_queue = PendingModificationsQueue(self._keep_fast_flags)

    @property
    def roblox_dirs(self) -> list[Path]:
        return list(self._roblox_dirs)

    def _migrate_legacy_macos_stash(self) -> None:
        """Assign the old shared ``Resources`` stash to the primary install."""
        if sys.platform != 'darwin' or not self._roblox_dirs:
            return
        legacy = self._stash_dir / 'Resources'
        if not legacy.is_dir():
            return
        primary = next(
            (path for path in self._roblox_dirs if path.name == 'Resources'),
            None,
        )
        if primary is None:
            return
        destination = resource_stash_dir(self._stash_dir, primary)
        if destination.exists():
            log_buffer.log(
                'Modifications',
                f'Legacy stash retained because {destination.name} already exists',
            )
            return
        shutil.move(str(legacy), str(destination))
        log_buffer.log(
            'Modifications',
            f'Migrated legacy macOS stash to {destination.name}',
        )

    def _record_permission_denied_dir(self, roblox_dir: Path) -> None:
        """Remember a protected Roblox install for the user-facing repair prompt."""
        try:
            path = roblox_dir.resolve()
        except OSError:
            path = roblox_dir
        lock: threading.Lock | None = _instance_attr(self, '_permission_denied_lock')
        if lock is None:
            self._permission_denied_lock = threading.Lock()
            lock = self._permission_denied_lock
        with lock:
            self._permission_denied_dirs.add(path)

    def take_permission_denied_dirs(self) -> list[Path]:
        """Return and clear protected installs recorded since the last poll."""
        lock: threading.Lock | None = _instance_attr(self, '_permission_denied_lock')
        if lock is None:
            return []
        denied_dirs: set[Path] | None = _instance_attr(self, '_permission_denied_dirs')
        if denied_dirs is None:
            return []
        with lock:
            paths = sorted(denied_dirs, key=lambda value: str(value).lower())
            denied_dirs.clear()
        return paths

    def _active_managed_resource_files(
        self,
        extra_paths: Iterable[Path] = (),
        *,
        existing_only: bool = True,
    ) -> list[Path]:
        """Return Roblox-version paths Fleasion currently owns."""
        files: list[Path] = []
        seen: set[str] = set()

        def _add(path: Path) -> None:
            try:
                key = str(path.resolve()).lower()
            except OSError:
                key = str(path).lower()
            if key in seen:
                return
            seen.add(key)
            files.append(path)

        data_obj = _instance_attr(self, '_data', {})
        entries = (
            cast('_ModificationData', data_obj).get('entries', [])
            if isinstance(data_obj, dict)
            else []
        )

        for roblox_dir in self._roblox_dirs:
            for entry in entries:
                target = entry.get('target_path', '')
                if not target:
                    continue
                if not (entry.get('source_type') and entry.get('source_value')):
                    continue
                if target.lower().endswith(('customfont.ttf',)) or entry.get('_is_font'):
                    font_root = content_prefixed_resource_root(roblox_dir)
                    _add(font_root / CUSTOM_FONT_REL)
                    families_dir = font_root / FAMILIES_REL
                    try:
                        for json_path in families_dir.glob('*.json'):
                            _add(json_path)
                    except OSError:
                        pass
                    continue
                try:
                    _add(roblox_dir / target_path_for_roblox_dir(target, roblox_dir))
                except ValueError as exc:
                    log_buffer.log(
                        'Modifications',
                        f'Skipping read-only guard for invalid target path {target!r}: {exc}',
                    )

            if isinstance(data_obj, dict) and cast('_ModificationData', data_obj).get(
                'fast_flags_enabled'
            ):
                for settings_path in client_settings_paths_for_resource_dir(roblox_dir):
                    _add(settings_path)

        for raw_path in extra_paths:
            _add(Path(raw_path))

        return [path for path in files if path.is_file()] if existing_only else files

    def _load_read_only_original_modes(self) -> dict[Path, int]:
        state_file: Path | None = _instance_attr(self, '_read_only_state_file')
        if state_file is None:
            return {}
        try:
            payload: object = json.loads(Path(state_file).read_text(encoding='utf-8'))
        except OSError, ValueError, TypeError, json.JSONDecodeError:
            return {}
        if not isinstance(payload, dict):
            return {}
        typed_payload = cast('dict[str, int | str]', payload)
        modes: dict[Path, int] = {}
        for raw_path, raw_mode in typed_payload.items():
            try:
                modes[Path(raw_path)] = int(raw_mode)
            except TypeError, ValueError:
                continue
        return modes

    def _save_read_only_original_modes_locked(self) -> None:
        state_file: Path | None = _instance_attr(self, '_read_only_state_file')
        if state_file is None:
            return
        protected: dict[Path, int] = _instance_attr(self, '_read_only_original_modes') or {}
        path = Path(state_file)
        if not protected:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = path.with_suffix(path.suffix + '.tmp')
            temp_path.write_text(
                json.dumps(
                    {str(file_path): stat.S_IMODE(mode) for file_path, mode in protected.items()},
                    indent=2,
                ),
                encoding='utf-8',
            )
            temp_path.replace(path)
        except OSError as exc:
            log_buffer.log('Modifications', f'Failed to persist read-only guard state: {exc}')

    def managed_resource_paths(self) -> list[Path]:
        """Return live and snapshot paths Fleasion must keep authoritative."""
        return self._active_managed_resource_files(existing_only=False)

    def protect_managed_files(self, extra_paths: Iterable[Path] = ()) -> None:
        """Mark Fleasion-managed Roblox files read-only until Fleasion needs to write."""
        if not bool(_instance_attr(self, '_read_only_lock_enabled', default=False)):
            return
        lock: threading.Lock | None = _instance_attr(self, '_fs_lock')
        if lock is None:
            self._protect_managed_files_locked(extra_paths)
            return
        with lock:
            self._protect_managed_files_locked(extra_paths)

    def _protect_managed_files_locked(self, extra_paths: Iterable[Path] = ()) -> None:
        if not bool(_instance_attr(self, '_read_only_lock_enabled', default=False)):
            return
        protected: dict[Path, int] | None = _instance_attr(self, '_read_only_original_modes')
        if protected is None:
            protected = {}
            self._read_only_original_modes = protected
        registered_extra_paths: set[Path] | None = _instance_attr(self, '_read_only_extra_paths')
        if registered_extra_paths is None:
            registered_extra_paths = set[Path]()
            self._read_only_extra_paths = registered_extra_paths
        registered_extra_paths.update(Path(path) for path in extra_paths)

        newly_protected = 0
        for path in self._active_managed_resource_files(registered_extra_paths):
            try:
                mode = path.stat().st_mode
            except OSError:
                continue
            if path not in protected:
                protected[path] = mode
                newly_protected += 1
            _set_read_only(path)

        if newly_protected:
            self._save_read_only_original_modes_locked()
            log_buffer.log(
                'Modifications',
                f'Read-only guarded {format_count(newly_protected, "managed Roblox file")}',
            )

    def _unlock_managed_files_locked(self) -> None:
        """Temporarily make guarded files writable without forgetting modes."""
        protected: dict[Path, int] = _instance_attr(self, '_read_only_original_modes') or {}
        for path in protected:
            try:
                if path.exists():
                    _clear_read_only(path)
            except OSError as exc:
                log_buffer.log(
                    'Modifications',
                    f'Failed to temporarily unlock managed file {path}: {exc}',
                )

    def clear_managed_file_read_only(
        self,
        extra_paths: Iterable[Path] = (),
        *,
        clear_untracked: bool = False,
    ) -> None:
        """Clear Fleasion's read-only guard from managed Roblox files."""
        lock: threading.Lock | None = _instance_attr(self, '_fs_lock')
        if lock is None:
            self._clear_managed_file_read_only_locked(extra_paths, clear_untracked=clear_untracked)
            return
        with lock:
            self._clear_managed_file_read_only_locked(extra_paths, clear_untracked=clear_untracked)

    def set_read_only_lock_enabled(self, enabled: bool) -> None:
        """Apply or remove the optional persistent modification-file guard."""
        enabled = bool(enabled)
        lock: threading.Lock | None = _instance_attr(self, '_fs_lock')
        if lock is None:
            self._read_only_lock_enabled = enabled
            if enabled:
                self._protect_managed_files_locked()
            else:
                self._clear_managed_file_read_only_locked()
            return
        with lock:
            self._read_only_lock_enabled = enabled
            if enabled:
                self._protect_managed_files_locked()
            else:
                self._clear_managed_file_read_only_locked()

    def _clear_managed_file_read_only_locked(
        self,
        extra_paths: Iterable[Path] = (),
        *,
        clear_untracked: bool = False,
    ) -> None:
        protected: dict[Path, int] | None = _instance_attr(self, '_read_only_original_modes')
        if protected is None:
            protected = {}
            self._read_only_original_modes = protected
        registered_extra_paths: set[Path] | None = _instance_attr(self, '_read_only_extra_paths')
        if registered_extra_paths is None:
            registered_extra_paths = set[Path]()
            self._read_only_extra_paths = registered_extra_paths

        paths: list[Path] = []
        seen: set[str] = set()

        def _add(path: Path) -> None:
            try:
                key = str(path.resolve()).lower()
            except OSError:
                key = str(path).lower()
            if key in seen:
                return
            seen.add(key)
            paths.append(path)

        for path in protected:
            _add(path)
        if clear_untracked:
            for path in self._active_managed_resource_files(registered_extra_paths):
                _add(path)
            for path in extra_paths:
                _add(Path(path))

        def _clear_path_guard(path: Path) -> bool:
            if not path.exists():
                return False
            original_mode = protected.get(path)
            if original_mode is None:
                # This may be a stale guard left by an older Fleasion build,
                # before original modes were restored exactly.
                _clear_read_only(path)
            else:
                path.chmod(stat.S_IMODE(original_mode))
            return True

        cleared = 0
        for path in paths:
            try:
                cleared += int(_clear_path_guard(path))
            except OSError as exc:
                log_buffer.log(
                    'Modifications',
                    f'Failed to clear read-only guard for {path}: {exc}',
                )
        protected.clear()
        registered_extra_paths.clear()
        self._save_read_only_original_modes_locked()
        if cleared:
            log_buffer.log(
                'Modifications',
                f'Cleared read-only guard for {format_count(cleared, "managed Roblox file")}',
            )

    # Persistence

    @staticmethod
    def _normalize_loaded_data(data: _ModificationData) -> _ModificationData:
        # Deduplicate entries by target_path, keeping the last (most recent)
        # entry per path. Duplicate entries could accumulate from older races.
        seen: dict[str, _ModificationEntry] = {}
        for entry in data.get('entries', []):
            target_path = entry.get('target_path', '')
            key = target_path or entry.get('id', str(id(entry)))
            seen[key] = entry
        data['entries'] = list(seen.values())
        if 'global_settings' not in data:
            data['global_settings'] = _GlobalSettings()
        legacy_framerate = data.get('fast_flags', {}).pop('framerate_cap', None)
        if legacy_framerate is not None and data['global_settings'].get('framerate_cap') is None:
            data['global_settings']['framerate_cap'] = legacy_framerate
        return data

    def _read_saved(self) -> _ModificationData | None:
        """Read the saved modifications, or return None when no file is in the way.

        Raises
        ------
        OSError
            If the file can't be read for now, so saving over it would lose it.
        """
        try:
            data = cast('_ModificationData', load_json_file(MODIFICATIONS_JSON))
            return self._normalize_loaded_data(data)
        except FileNotFoundError:
            return None
        except (ValueError, TypeError, AttributeError) as exc:
            self.saved_file_unreadable = True
            log_buffer.log('Modifications', f'The saved modifications are damaged: {exc}')
            if not set_unreadable_file_aside(MODIFICATIONS_JSON, 'Modifications'):
                msg = 'The damaged file could not be set aside'
                raise OSError(msg) from exc
            return None

    def _load_json(self) -> _ModificationData:
        empty: _ModificationData = {
            'entries': [],
            'fast_flags_enabled': False,
            'fast_flags': {},
            'global_settings': {},
        }
        for attempt in range(_READ_ATTEMPTS):
            if attempt:
                time.sleep(_READ_RETRY_SECONDS)
            try:
                return self._read_saved() or empty
            except OSError as exc:
                log_buffer.log('Modifications', f'Could not read saved modifications: {exc}')

        self.saved_file_unreadable = True
        self._saved_data_unread = True
        return empty

    def _merge_unread_data(self) -> None:
        """Add what the saved file holds to what changed since it couldn't be read."""
        saved = self._read_saved()
        self._saved_data_unread = False
        if saved is None:
            return

        changed = {entry.get('target_path') for entry in self.entries}
        self.entries[:0] = [
            entry for entry in saved['entries'] if entry.get('target_path') not in changed
        ]
        self._data['fast_flags_enabled'] = self.fast_flags_enabled or saved.get(
            'fast_flags_enabled', False
        )
        self._data['fast_flags'] = self.fast_flags or saved.get('fast_flags', {})
        self._data['global_settings'] = self.global_settings or saved['global_settings']

    def _save_json(self) -> None:
        with _SAVE_LOCK:
            if self._saved_data_unread:
                try:
                    self._merge_unread_data()
                except OSError as exc:
                    log_buffer.log(
                        'Modifications', f'Did not save over unread modifications: {exc}'
                    )
                    return

            # Other threads may add keys to an entry while it's being written
            snapshot = {**self._data, 'entries': [dict(entry) for entry in self.entries]}
            MODIFICATIONS_JSON.parent.mkdir(parents=True, exist_ok=True)
            write_json(MODIFICATIONS_JSON, cast('JsonValue', snapshot))

    def _migrate_target_paths_for_current_platform(self) -> bool:
        """Migrate resolved Linux paths back to portable logical targets."""
        changed = False
        for entry in self._data.get('entries', []):
            target = entry.get('target_path')
            if not target:
                continue
            mapped = canonical_target_path(target)
            if mapped.replace('\\', '/').strip('/') != str(target).replace('\\', '/').strip('/'):
                entry['target_path'] = mapped
                changed = True
        return changed

    # Entry CRUD

    @property
    def entries(self) -> list[_ModificationEntry]:
        return self._data.setdefault('entries', [])

    def _find_entry(self, entry_id: str) -> _ModificationEntry | None:
        for e in self.entries:
            if e.get('id') == entry_id:
                return e
        return None

    def add_entry(self, entry: _NewModificationEntry) -> str:
        """Add a new modification entry and eagerly apply it.

        If an entry with the same target_path already exists it is reused
        (acting as an update) to prevent duplicate entries from accumulating.
        """
        target = entry.get('target_path', '')
        if target:
            existing = next((e for e in self.entries if e.get('target_path') == target), None)
            if existing is not None:
                # Reuse the existing entry — delegate to update_entry.
                existing_id = existing['id']
                self.update_entry(
                    existing_id,
                    source_type=entry.get('source_type'),
                    source_value=entry.get('source_value'),
                    display_name=entry.get('display_name', existing.get('display_name', '')),
                    **{
                        k: cast('str | int | bool | None', v)
                        for k, v in entry.items()
                        if k
                        not in {
                            'id',
                            'status',
                            'error_message',
                            'converted_cache_path',
                            'target_path',
                            'source_type',
                            'source_value',
                            'display_name',
                        }
                    },
                )
                return existing_id

        entry_id = str(uuid.uuid4())
        cast('dict[str, object]', entry)['id'] = entry_id
        entry.setdefault('status', 'pending')
        entry.setdefault('error_message', None)
        entry.setdefault('converted_cache_path', None)
        stored_entry = cast('_ModificationEntry', entry)
        self.entries.append(stored_entry)
        self._save_json()

        run_in_thread(self._process_and_apply_entry)(
            stored_entry, stored_entry.get('_apply_gen', 0)
        )
        return entry_id

    def remove_entry(self, entry_id: str) -> bool:
        """Remove an entry and restore its original file."""
        entry = self._find_entry(entry_id)
        if entry is None:
            return True
        # Invalidate any in-flight apply before restoring the original file.
        entry['_apply_gen'] = entry.get('_apply_gen', 0) + 1
        if not self._try_restore_entry(entry):
            return False
        self._data['entries'] = [e for e in self.entries if e.get('id') != entry_id]
        self._save_json()
        # Notify the status bar that an entry was removed.
        self.restore_finished.emit()
        return True

    def update_entry(self, entry_id: str, **kwargs: str | int | bool | None) -> bool:
        """Update an entry's source, restore old files, and re-apply."""
        entry = self._find_entry(entry_id)
        if entry is None:
            return True
        # Invalidate any in-flight apply so its background thread discards
        # its result instead of overwriting the freshly-written new file.
        apply_gen = entry.get('_apply_gen', 0) + 1
        entry['_apply_gen'] = apply_gen
        # Only restore if there is an active source to undo.  When
        # source_type is None the entry was previously cleared and the
        # original Roblox file is already sitting at dst — calling
        # _restore_entry would incorrectly delete it via the "new file"
        # fallback branch.
        if entry.get('source_type') is not None and not self._try_restore_entry(entry):
            return False
        cast('dict[str, str | int | bool | None]', entry).update(kwargs)
        entry['status'] = 'pending'
        entry['error_message'] = None
        self._save_json()
        run_in_thread(self._process_and_apply_entry)(entry, apply_gen)
        return True

    def clear_entry(self, entry_id: str) -> bool:
        """Restore the original file and delete this entry from the list.

        Keeping cleared entries as 'not_set' ghosts causes two problems:
        1. reapply_all on the next startup may re-apply a modification the
           user explicitly reset (if source_type was still set).
        2. The JSON grows without bound as users add and reset modifications.
        Deleting the entry is safe: _sync_from_manager falls back to
        _check_for_orphaned_stash when no entry is found, so the row still
        detects any leftover stash from crash/external edits.
        """
        entry = self._find_entry(entry_id)
        if entry is None:
            return True
        # Invalidate any in-flight apply before restoring the original file.
        entry['_apply_gen'] = entry.get('_apply_gen', 0) + 1
        if not self._try_restore_entry(entry):
            return False
        self._data['entries'] = [e for e in self.entries if e.get('id') != entry_id]
        self._save_json()
        self.entry_status_changed.emit(entry_id, 'not_set', '')
        # Notify status bar that an active modification was cleared.
        self.restore_finished.emit()
        return True

    def _mark_restore_failed(self, entry: _ModificationEntry, exc: Exception) -> None:
        """Keep the entry visible when restoring its original file fails."""
        entry_id = entry.get('id', '')
        error = f'Failed to restore original file: {exc}'
        entry['status'] = 'error'
        entry['error_message'] = error
        self._save_json()
        if entry_id:
            self.entry_status_changed.emit(entry_id, 'error', error)
        log_buffer.log(
            'Modifications',
            f'Restore failed for {entry.get("display_name", "?")}: {exc}',
        )

    def _try_restore_entry(self, entry: _ModificationEntry) -> bool:
        boundary = _ExceptionBoundary(partial(self._mark_restore_failed, entry))
        with boundary:
            self._restore_entry(entry)
        return not boundary.failed

    @staticmethod
    def _run_best_effort(
        action: Callable[[], None],
        *,
        category: str,
        failure_prefix: str,
    ) -> bool:
        boundary = _ExceptionBoundary(
            lambda exc: log_buffer.log(category, f'{failure_prefix}: {exc}')
        )
        with boundary:
            action()
        return not boundary.failed

    @staticmethod
    def _run_best_effort_bytes(
        action: Callable[[], bytes],
        *,
        fallback: bytes,
        category: str,
        failure_prefix: str,
    ) -> bytes:
        with _ExceptionBoundary(lambda exc: log_buffer.log(category, f'{failure_prefix}: {exc}')):
            return action()
        return fallback

    # Processing & applying

    def _apply_cancelled(self, entry: _ModificationEntry, apply_gen: int) -> bool:
        """Whether the entry was changed, removed or restored since this apply began."""
        return entry.get('_apply_gen', 0) != apply_gen or all(
            tracked is not entry for tracked in self.entries
        )

    def _apply_entry_unchecked(self, entry: _ModificationEntry, apply_gen: int) -> None:
        data = self._resolve_source(entry)
        if data is None:
            msg = 'Could not resolve source data'
            raise ValueError(msg)

        target = entry.get('target_path', '')
        if target.lower().endswith(('customfont.ttf',)) or entry.get('_is_font'):
            if not validate_font_bytes(data):
                msg = 'Not a valid font file (invalid header)'
                raise ValueError(msg)
            self._write_to_installs(
                _font_helper_dirs(self._roblox_dirs),
                partial(self._apply_font_for_dir, data),
                partial(self._apply_cancelled, entry, apply_gen),
            )
            if self._apply_cancelled(entry, apply_gen):
                return
            entry['status'] = 'applied'
            entry['error_message'] = None
            self._save_json()
            self.entry_status_changed.emit(entry['id'], 'applied', '')
            return

        if target.lower().endswith('.mesh') and self._looks_like_obj(data):
            data = mesh.obj_to_mesh(data)
        data = self._coerce_replacement_for_target(target, data)
        self._stash_and_write(target, data, partial(self._apply_cancelled, entry, apply_gen))
        if self._apply_cancelled(entry, apply_gen):
            return

        entry['status'] = 'applied'
        entry['error_message'] = None
        self._save_json()
        self.entry_status_changed.emit(entry['id'], 'applied', '')

    def _mark_apply_failed(
        self,
        entry: _ModificationEntry,
        apply_gen: int,
        exc: Exception,
    ) -> None:
        entry_id = entry['id']
        if not self._apply_cancelled(entry, apply_gen):
            entry['status'] = 'error'
            entry['error_message'] = str(exc)
            self._save_json()
            self.entry_status_changed.emit(entry_id, 'error', str(exc))
        log_buffer.log(
            'Modifications',
            f'Error applying {entry.get("display_name", "?")}: {exc}',
        )

    def _process_and_apply_entry(self, entry: _ModificationEntry, apply_gen: int) -> None:
        """Resolve source, convert if needed, stash & write.

        ``apply_gen`` is the entry's generation when this apply was requested,
        because it can be cancelled before its thread starts.
        """
        entry_id = entry['id']
        self.apply_started.emit(entry_id)

        with _ExceptionBoundary(partial(self._mark_apply_failed, entry, apply_gen)):
            self._apply_entry_unchecked(entry, apply_gen)

        self.apply_finished.emit(entry_id)

    def _resolve_source(self, entry: _ModificationEntry) -> bytes | None:
        """Resolve the entry's source to raw bytes."""
        src_type = entry.get('source_type')
        src_value = cast('str', entry.get('source_value', ''))

        if src_type == 'local_file':
            p = Path(src_value)
            if not p.is_file():
                msg = f'File not found: {src_value}'
                raise FileNotFoundError(msg)
            return p.read_bytes()

        if src_type == 'bundled':
            # e.g. "bundled:empty.mp3" → strip prefix
            name = (
                src_value.replace('bundled:', '', 1)
                if src_value.startswith('bundled:')
                else src_value
            )
            # Special sentinel: write a zero-byte file (unsupported extension fallback)
            if name == 'zero':
                return b''
            bp = _bundled_path(name)
            if not bp.is_file():
                msg = f'Bundled file not found: {name}'
                raise FileNotFoundError(msg)
            return bp.read_bytes()

        if src_type == 'asset_id':
            return self._fetch_asset(src_value)

        if src_type == 'cdn_url':
            return self._fetch_cdn_url(src_value)

        return None

    def _fetch_cdn_url(self, url: str) -> bytes:
        """Download a CDN URL, caching to ModCache."""
        MOD_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
        # Preserve the file extension so _looks_like_obj can detect .obj files.
        ext = Path(urlparse(url).path).suffix.lower() or '.bin'
        cache_file = MOD_CACHE_DIR / f'cdn_{url_hash}{ext}'

        if cache_file.is_file():
            return cache_file.read_bytes()

        try:
            data = http_get(url, timeout=30, headers={'User-Agent': 'Mozilla/5.0'})
        except URLError as exc:
            msg = f'CDN download failed: {exc}'
            raise RuntimeError(msg) from exc

        cache_file.write_bytes(data)
        return data

    def _fetch_asset(self, asset_id: str) -> bytes:
        """Download an asset by ID, caching to ModCache."""
        cache_file = MOD_CACHE_DIR / f'{asset_id}.bin'
        if cache_file.is_file():
            return cache_file.read_bytes()

        if self._cache_scraper is None:
            msg = 'No cache scraper available. Asset ID download requires the proxy to be running.'
            raise RuntimeError(msg)

        # One missing login must not hold up every other modification
        extra_hdrs: dict[str, str] = {}
        cookie = roblox_auth.get_roblosecurity(include_keychain_browsers=True)
        if cookie:
            extra_hdrs['Cookie'] = f'.ROBLOSECURITY={cookie};'
        data, status = self._cache_scraper.fetch_asset_with_place_id_retry(
            str(asset_id), extra_headers=extra_hdrs or None
        )
        if data is None:
            if not cookie and sys.platform == 'darwin':
                self._reapply_assets_after_sign_in(self._cache_scraper)
            if status == 403:
                msg = 'Asset not found or private. Add .ROBLOSECURITY cookie.'
                raise PermissionError(msg)
            msg = f'Asset download failed (HTTP {status})'
            raise RuntimeError(msg)

        cache_file.write_bytes(data)
        return data

    @run_in_thread
    def _reapply_assets_after_sign_in(self, cache_scraper: _CacheScraperLike) -> None:
        """Wait for a login, then retry the assets that failed without one."""
        if not self._sign_in_wait_lock.acquire(blocking=False):
            return
        try:
            signed_in = cache_scraper.get_roblosecurity(wait=True) is not None
        finally:
            self._sign_in_wait_lock.release()
        if not signed_in:
            return

        failed = [
            (entry, entry.get('_apply_gen', 0))
            for entry in self.entries
            if entry.get('source_type') == 'asset_id' and entry.get('status') == 'error'
        ]
        for entry, apply_gen in failed:
            self._process_and_apply_entry(entry, apply_gen)

    @staticmethod
    def _looks_like_obj(data: bytes) -> bool:
        """Heuristic: does this data look like a Wavefront OBJ?"""
        head = data[:512].decode('utf-8', errors='ignore')
        return head.lstrip().startswith(('v ', 'vn ', '#', 'o ', 'g '))

    @staticmethod
    def _is_ktx(data: bytes) -> bool:
        return texture.strip_ktx_prefix(data) is not None

    def _convert_replacement_to_ktx2(self, target_path: str, data: bytes) -> bytes:
        mipmap_mode = texture.mipmap_mode_for_texture_name(target_path)
        digest = hashlib.sha256(
            data
            + target_path.encode('utf-8')
            + texture.RGBA8_MIPS_VERSION
            + str(mipmap_mode).encode('ascii')
        ).hexdigest()[:16]
        out_path = MOD_CACHE_DIR / f'ktx2_{digest}.ktx2'
        if not out_path.exists():
            texture.image_to_ktx2(data, mipmap_mode=mipmap_mode, out=out_path)
        return out_path.read_bytes()

    def _coerce_replacement_for_target(self, target_path: str, data: bytes) -> bytes:
        """Convert image replacements to KTX2 when replacing KTX-backed targets."""
        if self._is_ktx(data):
            return data

        roblox_dirs: list[Path] = _instance_attr(self, '_roblox_dirs', [])
        originals = [
            read_current_platform_original_asset(target_path, roblox_dir)
            for roblox_dir in roblox_dirs
        ]
        if not originals:
            originals.append(read_current_platform_original_asset(target_path))
        if not any(original is not None and self._is_ktx(original) for original in originals):
            return data

        return self._run_best_effort_bytes(
            partial(self._convert_replacement_to_ktx2, target_path, data),
            fallback=data,
            category='Modifications',
            failure_prefix=f'KTX2 conversion skipped for {target_path}',
        )

    # Stash & write / restore

    def _original_for_dir(self, target_path: str, roblox_dir: Path) -> OriginalFile:
        relative = target_path_for_roblox_dir(target_path, roblox_dir)
        backup = resource_stash_dir(self._stash_dir, roblox_dir) / relative
        return OriginalFile.with_backup(
            roblox_dir / relative, backup, client_version_of(roblox_dir)
        )

    def _write_to_installs(
        self,
        roblox_dirs: list[Path],
        write: Callable[[Path], None],
        cancelled: Callable[[], bool] | None,
    ) -> None:
        """Run one write per install, unless it was cancelled while preparing it."""
        with self._fs_lock:
            # Undoing a modification takes the same lock, so it can't start in between
            if cancelled is not None and cancelled():
                return
            self._unlock_managed_files_locked()
            try:
                refused_dirs: list[Path] = []
                failures: list[OSError] = []
                for roblox_dir in roblox_dirs:
                    try:
                        write(roblox_dir)
                    except OSError as exc:
                        if is_write_refusal(exc):
                            self._record_permission_denied_dir(roblox_dir)
                            refused_dirs.append(roblox_dir)
                        else:
                            failures.append(exc)

                # One install that can't be changed must not keep the others from it
                if refused_dirs:
                    failed_paths = ', '.join(str(path) for path in refused_dirs)
                    msg = f'Permission denied in Roblox installation(s): {failed_paths}'
                    raise PermissionError(msg)
                if failures:
                    raise failures[0]
            finally:
                self._protect_managed_files_locked()

    def _stash_and_write(
        self,
        target_path_rel: str,
        new_bytes: bytes,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """Stash the original file and write the mod in every Roblox dir."""
        self._write_to_installs(
            self._roblox_dirs,
            lambda roblox_dir: self._original_for_dir(target_path_rel, roblox_dir).write(new_bytes),
            cancelled,
        )

    def _apply_font_for_dir(self, font_data: bytes, roblox_dir: Path) -> None:
        apply_custom_font(
            font_data,
            [roblox_dir],
            self._stash_dir,
            family_manifest_loader=lambda resource_dir: read_current_platform_original_directory(
                FAMILIES_REL,
                resource_dir=resource_dir,
            ),
        )

    def _restore_target_locked(self, target: str) -> bool:
        """Restore one target in every install, and report whether any had a record."""
        restored = False
        failures: list[OSError] = []
        for roblox_dir in self._roblox_dirs:
            try:
                restored = self._original_for_dir(target, roblox_dir).restore() or restored
            except ValueError as exc:
                log_buffer.log(
                    'Modifications',
                    f'Skipping restore for invalid target path {target!r}: {exc}',
                )
            except OSError as exc:
                failures.append(exc)

        # One protected install must not leave the others modified
        if failures:
            raise failures[0]
        return restored

    def _restore_entry(self, entry: _ModificationEntry) -> None:
        """Undo a single entry: restore the stash or delete the mod file."""
        target = entry.get('target_path', '')

        # Font special-case
        if target.lower().endswith(('customfont.ttf',)) or entry.get('_is_font'):
            failures: list[OSError] = []
            with self._fs_lock:
                for roblox_dir in _font_helper_dirs(self._roblox_dirs):
                    try:
                        restore_font_families([roblox_dir], self._stash_dir)
                    except OSError as exc:
                        failures.append(exc)
            if failures:
                raise failures[0]
            return

        with self._fs_lock:
            self._restore_target_locked(target)

    def restore_orphaned_stash(self, target_path: str) -> bool:
        """Restore an orphaned stash file that has no tracked JSON entry.

        Returns True if at least one stash was found and restored.  Called by
        the UI when a row detects a stash on disk (e.g. manual file edit, crash)
        but has no active modification entry to clear.
        """
        with self._fs_lock:
            return self._restore_target_locked(target_path)

    # Bulk operations

    def restore_all(self) -> None:
        """Restore every applied modification and fast-flags."""
        self.clear_managed_file_read_only()
        with self._fs_lock:
            self._restores += 1

        try:
            for entry in self.entries:
                # An apply still running would undo the restore
                entry['_apply_gen'] = entry.get('_apply_gen', 0) + 1

                # Whatever its status, the entry may have changed some installs
                self._run_best_effort(
                    partial(self._restore_entry, entry),
                    category='Modifications',
                    failure_prefix=f'Restore failed for {entry.get("display_name", "?")}',
                )

            for roblox_dir in self._roblox_dirs:
                self._run_best_effort(
                    partial(self._restore_leftovers, roblox_dir),
                    category='Modifications',
                    failure_prefix=f'Restoring leftovers failed in {roblox_dir}',
                )

            # Turning FastFlags off can have failed, which leaves them in Roblox
            with self._fs_lock:
                self._restore_fast_flags_locked()
        finally:
            self.clear_managed_file_read_only()

        self.restore_finished.emit()
        log_buffer.log('Modifications', 'All modifications restored')

    def _restore_leftovers(self, roblox_dir: Path) -> None:
        """Restore what an install's originals show as modified without an entry for it.

        A crash leaves modifications behind, and the saved entries can be lost.
        """
        stash = resource_stash_dir(self._stash_dir, roblox_dir)
        failures: list[OSError] = []
        with self._fs_lock:
            try:
                restore_font_families([roblox_dir], self._stash_dir)
            except OSError as exc:
                failures.append(exc)

            for original in recorded_originals(stash, roblox_dir, client_version_of(roblox_dir)):
                if original.backup.relative_to(stash) in _NOT_MODIFICATIONS:
                    continue
                try:
                    original.restore()
                except OSError as exc:
                    failures.append(exc)
        if failures:
            raise failures[0]

    def _restore_fast_flags_locked(self) -> None:
        """Undo flags and framerate cap, which no write may get in between of."""
        self._run_best_effort(
            self.fflag_manager.restore, category='FastFlags', failure_prefix='Restore failed'
        )
        self._run_best_effort(
            self.global_settings_manager.restore,
            category='GlobalSettings',
            failure_prefix='Restore failed',
        )

    def reapply_all(self) -> None:
        """Re-apply all entries (crash recovery on startup)."""
        restores = self._restores

        # Entries reset while this runs must not come back
        pending = [
            (entry, entry.get('_apply_gen', 0))
            for entry in self.entries
            if entry.get('source_type') and entry.get('source_value')
        ]
        for entry, apply_gen in pending:
            self._process_and_apply_entry(entry, apply_gen)

        with self._fs_lock:
            # Flags restored while this ran must not come back either
            if self.fast_flags_enabled and self._restores == restores:
                if self.fast_flags:
                    self._write_fast_flags_locked(self.fast_flags)
                self.sync_saved_global_settings()

        log_buffer.log('Modifications', 'Re-applied all modifications (crash recovery)')

    # Fast-flag helpers (delegated to FastFlagManager)

    @property
    def fast_flags_enabled(self) -> bool:
        return self._data.get('fast_flags_enabled', False)

    @fast_flags_enabled.setter
    def fast_flags_enabled(self, value: bool) -> None:
        self._data['fast_flags_enabled'] = value
        if not value:
            self.pending_modifications_queue.clear()
            with self._fs_lock:
                self._unlock_managed_files_locked()
                try:
                    self._restore_fast_flags_locked()
                finally:
                    self._protect_managed_files_locked()
        self._save_json()

    @property
    def fast_flags(self) -> _FastFlagSettings:
        return self._data.get('fast_flags', {})

    @fast_flags.setter
    def fast_flags(self, settings: _FastFlagSettings) -> None:
        self._keep_fast_flags(settings)

    def _keep_fast_flags(self, settings: _FastFlagSettings) -> None:
        """Save the chosen fast-flags without writing them to Roblox."""
        self._data['fast_flags'] = cast(
            '_FastFlagSettings',
            {k: v for k, v in settings.items() if k != 'framerate_cap'},
        )
        self._save_json()

    @property
    def global_settings(self) -> _GlobalSettings:
        return self._data.setdefault('global_settings', {})

    @global_settings.setter
    def global_settings(self, settings: _GlobalSettings) -> None:
        self._data['global_settings'] = settings
        self._save_json()

    def _saved_framerate_cap(self) -> int:
        """The cap the user chose in Fleasion; 0 when they left it at Default."""
        value = self.global_settings.get('framerate_cap')
        if value is None:
            value = self.fast_flags.get('framerate_cap')
        if value is None or value in {'', 'Default'}:
            return 0
        try:
            return int(value)
        except TypeError, ValueError:
            return 0

    def managed_framerate_cap(self) -> int:
        """Return the enabled, explicitly configured cap for managed launches."""
        return max(0, self._saved_framerate_cap()) if self.fast_flags_enabled else 0

    @property
    def framerate_cap(self) -> int:
        value = self.global_settings.get('framerate_cap')
        if value is None:
            value = self.fast_flags.get('framerate_cap')
        if value is None:
            # A legacy Fleasion version could leave an XML cap without a
            # corresponding saved setting. Reflect the actual active value in
            # the UI instead of presenting it as "Default".
            value = self.global_settings_manager.read_framerate_cap()
        if value is None or not value:
            return 0
        if value == 'Default':
            return 0
        try:
            return int(value)
        except TypeError, ValueError:
            return 0

    @framerate_cap.setter
    def framerate_cap(self, value: int | None) -> None:
        settings = cast('_GlobalSettings', dict(self.global_settings))
        settings['framerate_cap'] = None if value is None or value == 0 else int(value)
        self.global_settings = settings

    def sync_saved_global_settings(self) -> None:
        """Write the saved global settings to Roblox, or restore defaults.

        Only a cap chosen in Fleasion is written. ``framerate_cap`` falls back
        to the value Roblox already has for display, and writing that back
        would make Fleasion take over the user's own in-game setting.
        """
        framerate = self._saved_framerate_cap()
        if framerate:
            self.global_settings_manager.write(framerate)
        else:
            self.global_settings_manager.restore()

    def reset_framerate_cap(self) -> None:
        """Handle an explicit UI request to return Roblox to its default cap."""
        self.global_settings_manager.reset_framerate_cap()

    def write_fast_flags(self, settings: _FastFlagSettings) -> None:
        """Save fast-flags, and write them to disk while they are enabled.

        A delayed or queued write can arrive after the user turned them off.
        """
        self._keep_fast_flags(settings)
        with self._fs_lock:
            if self.fast_flags_enabled:
                self._write_fast_flags_locked(settings)
                self.sync_saved_global_settings()

    def _write_fast_flags_locked(self, settings: _FastFlagSettings) -> None:
        self._unlock_managed_files_locked()
        try:
            for roblox_dir in self.fflag_manager.write(settings):
                self._record_permission_denied_dir(roblox_dir)
        finally:
            self._protect_managed_files_locked()

    def reassert_macos_bootstrapper_fast_flags(self) -> int:
        """Restore Fleasion's flags after a bootstrapper rewrites launch settings."""
        if not self._data.get('fast_flags_enabled') or not self._data.get('fast_flags'):
            return 0
        with self._fs_lock:
            updated = self.fflag_manager.reassert_macos_bootstrapper_flags(self._data['fast_flags'])
            if updated:
                self._protect_managed_files_locked()
            return updated

    def refresh_roblox_dirs(self, *, reapply_if_changed: bool = False) -> bool:
        """Re-discover Roblox directories (e.g. after an update)."""
        previous = {str(path.resolve()).lower() for path in self._roblox_dirs}
        roblox_dirs = _find_roblox_dirs()
        migrate_legacy_windows_stashes(self._stash_dir, roblox_dirs)
        self._roblox_dirs = roblox_dirs
        self.fflag_manager.update_roblox_dirs(self._roblox_dirs)
        settings_changed = self.global_settings_manager.refresh_roblox_dirs()
        current = {str(path.resolve()).lower() for path in self._roblox_dirs}
        log_buffer.log(
            'Modifications',
            f'Refreshed: {format_count(self._roblox_dirs, "Roblox dir")}',
        )
        changed = current != previous or settings_changed
        if changed and reapply_if_changed:
            self.reapply_all()
        return changed

    def _apply_pending_framerate(self, framerate: int) -> None:
        if framerate:
            self.sync_saved_global_settings()
        else:
            self.reset_framerate_cap()

    def apply_pending_modifications(self) -> None:
        """Apply all pending modifications that were queued while Roblox was running."""
        flags, framerate = self.pending_modifications_queue.get_pending()

        if flags is not None and self._run_best_effort(
            partial(self.write_fast_flags, flags),
            category='Modifications',
            failure_prefix='Error applying queued Fast Flags',
        ):
            log_buffer.log('Modifications', 'Applied queued Fast Flags after Roblox exit')

        if framerate is not None and self._run_best_effort(
            partial(self._apply_pending_framerate, framerate),
            category='Modifications',
            failure_prefix='Error applying queued framerate cap',
        ):
            log_buffer.log('Modifications', 'Applied queued framerate cap after Roblox exit')
