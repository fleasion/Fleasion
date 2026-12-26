"""Serialized Roblox Player lifecycle for explicit Env Proxy mode."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.config.types import ProxyMode
from fleasion.proxy.system import host_os
from fleasion.utils.linux.client_keys import (
    ROSEMARY_CLIENT_KEYS,
    SOBER_SESSION_IDENTITY,
    RosemaryProxyStatus,
)
from fleasion.utils.logging import log_buffer
lazy from fleasion.utils.linux import desktop as platform_linux
lazy from fleasion.utils.windows import desktop as platform_windows

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.config.settings import Settings
    from fleasion.proxy.master import ProxyMaster


type _PlayerIdentity = tuple[int, str] | tuple[str, int] | tuple[str, int, float] | tuple[str, str]


class _LifecycleOperationError(RuntimeError):
    """Wrap an unexpected failure at the lifecycle integration boundary."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.cause = cause


class _IntentionalRelaunchWindow:
    """Track and close the sampled intentional Player-exit window exactly once."""

    def __init__(self, mark: Callable[[], None], finish: Callable[[], None]) -> None:
        self._mark = mark
        self._finish = finish
        self._active = False

    def mark(self) -> None:
        if self._active:
            return
        self._mark()
        self._active = True

    def finish(self) -> None:
        if not self._active:
            return
        self._finish()
        self._active = False


def _call_lifecycle_operation(operation: Callable[[], bool]) -> bool:
    try:
        return operation()
    except Exception as exc:
        raise _LifecycleOperationError(exc) from exc


def _is_gdk_repair_path(path: Path) -> bool:
    """Return whether *path* is a GDK Player, or False where the Windows helpers cannot load."""
    try:
        return platform_windows.is_roblox_gdk_exe_path(path)
    except ImportError, OSError:
        return False


def _is_started_windows_player(identity: tuple[object, ...] | None) -> bool:
    """Return whether *identity* is another Player that Env Proxy started on Windows."""
    return bool(
        host_os.IS_WINDOWS
        and identity
        and platform_windows.env_proxy_players.was_started(identity[0])
    )


class EnvProxyLifecycleController:
    """Own Env conversion, bounded CA repair relaunches, and ordered exit."""

    def __init__(
        self,
        *,
        settings: Settings,
        proxy_master: ProxyMaster,
        resolve_player_exe: Callable[[], Path | None],
        relaunch_player: Callable[
            [str, str | None, bool, threading.Event, Path | None, bool], bool
        ],
        is_player_running: Callable[[], bool],
        get_player_identity: Callable[[], _PlayerIdentity | None],
        terminate_player: Callable[[], bool],
        wait_for_player_exit: Callable[[float], bool],
        adopted_player: bool = False,
        max_repairs: int = 2,
    ) -> None:
        self._settings = settings
        self._proxy_master = proxy_master
        self._resolve_player_exe = resolve_player_exe
        self._relaunch_player = relaunch_player
        self._is_player_running = is_player_running
        self._get_player_identity = get_player_identity
        self._terminate_player = terminate_player
        self._wait_for_player_exit = wait_for_player_exit
        self._max_repairs = max(0, int(max_repairs))
        self._operation_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._owned_player_identity = (
            get_player_identity() if adopted_player and is_player_running() else None
        )
        self._intentional_exit_window: tuple[float, float | None] | None = None
        self._shutting_down = False
        self._rosemary_relaunch_attempted: _PlayerIdentity | None = None

    @property
    def owns_player(self) -> bool:
        with self._state_lock:
            return self._owned_player_identity is not None

    @property
    def operation_in_progress(self) -> bool:
        return self._operation_lock.locked()

    def consume_intentional_player_exit(self, observed_at: float | None = None) -> bool:
        """Classify a sampled down edge against the exact relaunch window."""
        sample_time = time.monotonic() if observed_at is None else observed_at
        with self._state_lock:
            window = self._intentional_exit_window
            if window is None:
                return False
            started_at, finished_at = window
            intentional = started_at <= sample_time and (
                finished_at is None or sample_time <= finished_at
            )
            if intentional:
                self._intentional_exit_window = None
            return intentional

    def note_unexpected_player_exit(self) -> None:
        with self._state_lock:
            self._owned_player_identity = None

    def _mark_intentional_relaunch(self) -> None:
        with self._state_lock:
            self._intentional_exit_window = (time.monotonic(), None)

    def _finish_intentional_relaunch(self) -> None:
        with self._state_lock:
            window = self._intentional_exit_window
            if window is not None:
                self._intentional_exit_window = (window[0], time.monotonic())

    def _mark_owned(self, *, owned: bool) -> None:
        identity = self._get_player_identity() if owned else None
        with self._state_lock:
            self._owned_player_identity = identity

    def _owned_identity(self) -> object | None:
        with self._state_lock:
            return self._owned_player_identity

    def _enabled(self) -> bool:
        return (
            not self._shutting_down
            and not self._cancel_event.is_set()
            and self._settings.proxy_features_enabled
            and self._settings.proxy_mode is ProxyMode.ENV
        )

    def _run_serialized_operation(
        self,
        failure_label: str,
        operation: Callable[[], bool],
    ) -> bool:
        if not self._enabled() or not self._operation_lock.acquire(blocking=False):
            return False
        try:
            return _call_lifecycle_operation(operation)
        except _LifecycleOperationError as wrapped:
            exc = wrapped.cause
            log_buffer.log(
                'Launcher',
                f'{failure_label}: {type(exc).__name__}: {exc}',
            )
            return False
        finally:
            self._operation_lock.release()

    def handle_player_launch(
        self,
        exe_path: Path | None = None,
        launch_target: str | None = None,
        *,
        player_already_stopped: bool = False,
    ) -> bool:
        """Convert one Player launch and keep its CA healthy for ten seconds."""
        return self._run_serialized_operation(
            'Env Proxy Player lifecycle failed',
            lambda: self._handle_player_launch(
                exe_path,
                launch_target,
                player_already_stopped=player_already_stopped,
            ),
        )

    def _handle_player_launch(
        self,
        exe_path: Path | None,
        launch_target: str | None,
        *,
        player_already_stopped: bool,
    ) -> bool:
        intentional_window = _IntentionalRelaunchWindow(
            self._mark_intentional_relaunch,
            self._finish_intentional_relaunch,
        )
        if player_already_stopped:
            # The macOS URI watcher already issued SIGKILL. Mark the exit before
            # preparation/replay work so the slower status timer cannot classify
            # it as an unexpected Player shutdown.
            intentional_window.mark()
        try:
            return self._handle_player_launch_inner(
                exe_path,
                launch_target,
                player_already_stopped=player_already_stopped,
                intentional_window=intentional_window,
            )
        finally:
            intentional_window.finish()

    def _handle_player_launch_inner(
        self,
        exe_path: Path | None,
        launch_target: str | None,
        *,
        player_already_stopped: bool,
        intentional_window: _IntentionalRelaunchWindow,
    ) -> bool:
        if not self._proxy_master.wait_for_env_proxy_ready(timeout=15.0):
            log_buffer.log('Launcher', 'Env Proxy launch skipped: proxy did not become ready')
            return False

        current_exe = (
            exe_path
            if player_already_stopped and exe_path is not None
            else self._resolve_player_exe() or exe_path
        )
        if current_exe is None:
            log_buffer.log('Launcher', 'Env Proxy launch skipped: Player path is unavailable')
            return False

        prepared = self._proxy_master.ca_guard.ensure(
            Path(current_exe),
            settle=(
                not host_os.IS_WINDOWS and not player_already_stopped and self._is_player_running()
            ),
        )
        if not prepared.get('success'):
            log_buffer.log(
                'Certificate',
                'Env Proxy launch stopped before relaunch: '
                f'{prepared.get("path") or "cacert.pem"}: '
                f'{prepared.get("error") or "verification failed"}',
            )
            return False

        if not self._enabled():
            return False
        self._proxy_master.prepare_custom_fflags_for_player_launch()
        intentional_window.mark()
        try:
            force = False
            relaunched = self._relaunch_player(
                self._proxy_master.roblox_env_proxy_url(),
                launch_target,
                force,
                self._cancel_event,
                Path(current_exe),
                player_already_stopped,
            )
        finally:
            intentional_window.finish()
        if not relaunched:
            return False
        log_buffer.log(
            'Certificate',
            'Env Proxy Player relaunch handoff returned; assigning ownership',
        )
        self._mark_owned(owned=True)
        log_buffer.log(
            'Certificate',
            'Env Proxy Player ownership assigned; CA monitoring started',
        )

        # A browser URI can carry a one-time credential. LaunchServices has
        # consumed the in-memory target by this point; never retain it for later
        # CA-repair attempts.
        return self._monitor_owned_player(Path(current_exe), relaunch_on_repair=True)

    def handle_intercepted_player_launch(
        self,
        exe_path: Path,
        launch_target: str,
    ) -> bool:
        """Relaunch a macOS URI Player that the fast watcher already stopped."""
        return self.handle_player_launch(
            exe_path,
            launch_target,
            player_already_stopped=True,
        )

    def handle_adopted_player_launch(self, exe_path: Path | None = None) -> bool:
        """Monitor a package-activated Player without synthetic relaunch."""
        return self._run_serialized_operation(
            'Env Proxy adopted Player lifecycle failed',
            lambda: self._handle_adopted_player_launch(exe_path),
        )

    def _handle_adopted_player_launch(self, exe_path: Path | None) -> bool:
        if not self._proxy_master.wait_for_env_proxy_ready(timeout=15.0):
            log_buffer.log(
                'Launcher', 'Env Proxy adopted launch skipped: proxy did not become ready'
            )
            return False

        current_exe = self._resolve_player_exe() or exe_path
        if current_exe is None:
            log_buffer.log(
                'Launcher', 'Env Proxy adopted launch skipped: Player path is unavailable'
            )
            return False

        prepared = self._proxy_master.ca_guard.ensure(
            Path(current_exe), settle=not host_os.IS_WINDOWS and self._is_player_running()
        )
        if not prepared.get('success'):
            log_buffer.log(
                'Certificate',
                f'Env Proxy adopted launch stopped before monitoring: '
                f'{prepared.get("path") or "cacert.pem"}: '
                f'{prepared.get("error") or "verification failed"}',
            )
            return False
        if not self._enabled():
            return False

        if host_os.IS_LINUX and self._proxy_master.linux_client.key in ROSEMARY_CLIENT_KEYS:
            status = platform_linux.running_rosemary_proxy_status(
                self._proxy_master.roblox_env_proxy_url()
            )
            if status is not RosemaryProxyStatus.CONFIGURED:
                return self._relaunch_unproxied_rosemary(current_exe, status)

        self._mark_owned(owned=True)
        if prepared.get('splice'):
            log_buffer.log(
                'TLS',
                'Env Proxy Player inherited proxy settings; live TLS splice is '
                'armed, but decrypted traffic has not yet been verified',
            )
        else:
            log_buffer.log(
                'Certificate',
                'Env Proxy adopted Player ownership assigned; CA monitoring started',
            )
        # The initial Xbox/GDK package activation already supplied the
        # environment, so it must not be synthetically relaunched. If the
        # package overwrites cacert.pem later, however, an in-place write loses
        # immediately; repair through package-aware activation so the next
        # process starts with the prepared CA.
        gdk_repair_relaunch = _is_gdk_repair_path(Path(current_exe))
        return self._monitor_owned_player(Path(current_exe), relaunch_on_repair=gdk_repair_relaunch)

    def _relaunch_unproxied_rosemary(self, current_exe: Path, status: RosemaryProxyStatus) -> bool:
        self._mark_owned(owned=False)
        identity = self._get_player_identity()
        if status is not RosemaryProxyStatus.MISSING or identity is None or not self._enabled():
            log_buffer.log(
                'Launcher', f'Rosemary Env Proxy routing could not be verified ({status})'
            )
            return False
        if identity == self._rosemary_relaunch_attempted:
            return False
        self._rosemary_relaunch_attempted = identity
        log_buffer.log('Launcher', 'Rosemary Player lacks Env Proxy routing; replaying launch')
        relaunched = self._handle_player_launch(current_exe, None, player_already_stopped=False)
        if not relaunched:
            log_buffer.log('Launcher', 'Rosemary Env Proxy relaunch or verification failed')
        return relaunched

    def _monitor_owned_player(
        self,
        current_exe: Path,
        *,
        relaunch_on_repair: bool,
        launch_target: str | None = None,
    ) -> bool:
        """Monitor an owned Player and apply the bounded CA repair policy."""
        for repair_number in range(self._max_repairs + 1):
            if not self._enabled():
                break
            current_exe = self._resolve_player_exe() or current_exe
            health = self._proxy_master.ca_guard.monitor(Path(current_exe), self._cancel_event)
            if health.get('success'):
                # Refresh the token after startup settles. Sober in particular
                # transitions from its launcher to a long-lived engine process.
                self._mark_owned(owned=True)
                if health.get('splice'):
                    log_buffer.log(
                        'TLS',
                        'Live TLS splice transport ready; awaiting routed '
                        'application traffic to verify decryption',
                    )
                else:
                    log_buffer.log(
                        'Certificate',
                        'Env Proxy Player cacert.pem remained healthy through launch',
                    )
                return True
            if health.get('cancelled'):
                break
            if repair_number >= self._max_repairs:
                log_buffer.log(
                    'Certificate',
                    f'Env Proxy CA repair stopped after {self._max_repairs} relaunches: '
                    f'{health.get("path") or "cacert.pem"}: '
                    f'{health.get("error") or "verification failed"}',
                )
                self._terminate_owned_player()
                break

            repaired = self._proxy_master.ca_guard.ensure(Path(current_exe), settle=False)
            if not repaired.get('success'):
                log_buffer.log(
                    'Certificate',
                    f'Env Proxy CA repair failed: {repaired.get("path") or "cacert.pem"}: '
                    f'{repaired.get("error") or "verification failed"}',
                )
                self._terminate_owned_player()
                break
            if not self._enabled():
                break
            if not relaunch_on_repair:
                self._mark_owned(owned=True)
                log_buffer.log(
                    'Certificate',
                    'Env Proxy adopted Player CA repair '
                    f'{repair_number + 1}/{self._max_repairs} applied',
                )
                continue

            self._proxy_master.prepare_custom_fflags_for_player_launch()
            self._mark_intentional_relaunch()
            try:
                force = True
                player_already_stopped = False
                relaunched = self._relaunch_player(
                    self._proxy_master.roblox_env_proxy_url(),
                    launch_target,
                    force,
                    self._cancel_event,
                    Path(current_exe),
                    player_already_stopped,
                )
            finally:
                self._finish_intentional_relaunch()
            if not relaunched:
                log_buffer.log('Launcher', 'Env Proxy CA repair relaunch failed')
                break
            self._mark_owned(owned=True)
            log_buffer.log(
                'Certificate',
                f'Env Proxy CA repair relaunch {repair_number + 1}/{self._max_repairs} completed',
            )
        return False

    def cancel(self) -> None:
        with self._state_lock:
            self._shutting_down = True
        self._cancel_event.set()

    def _terminate_owned_player(self) -> bool:
        owned_identity = self._owned_identity()
        current_identity = self._get_player_identity()
        if owned_identity is None and current_identity is not None:
            # Sober can already be running when Fleasion starts, or a brief
            # launcher/engine detection gap can clear its adoption token
            # Only reclaim a scope that sent verified decrypted proxy traffic
            verified_identity = self._proxy_master.verified_sober_session_identity()
            if (
                current_identity[0] == SOBER_SESSION_IDENTITY
                and current_identity == verified_identity
            ):
                owned_identity = current_identity
                log_buffer.log(
                    'Launcher',
                    'Recovered Sober exit ownership from verified Env Proxy traffic',
                )
        if owned_identity is None:
            if current_identity is not None:
                log_buffer.log(
                    'Launcher',
                    'Env Proxy Player was never assigned exit ownership; leaving it running',
                )
            self._mark_owned(owned=False)
            return True
        if current_identity != owned_identity and not _is_started_windows_player(current_identity):
            if current_identity is not None:
                log_buffer.log(
                    'Launcher',
                    'Env Proxy Player identity changed; leaving the replacement process untouched',
                )
            self._mark_owned(owned=False)
            return True
        self._terminate_player()
        exited = self._wait_for_player_exit(5.0)
        if exited:
            self._mark_owned(owned=False)
        return bool(exited)

    def close_owned_player_for_exit(self, *, timeout: float = 20.0) -> bool:
        """Cancel launch work, then close only a Player this controller owns."""
        self.cancel()
        acquired = self._operation_lock.acquire(timeout=max(0.0, timeout))
        if not acquired:
            log_buffer.log('Launcher', 'Timed out waiting for Env Proxy launch work to stop')
            return False
        try:
            if host_os.IS_WINDOWS:
                # The proxy is about to stop, and each of these Players needs it
                platform_windows.close_other_env_proxy_players()
            return self._terminate_owned_player()
        finally:
            self._operation_lock.release()

    def preserve_owned_player_for_restart(self) -> bool:
        """Cancel work and report whether the next Fleasion can adopt Player."""
        self.cancel()
        deadline = time.monotonic() + 8.0
        while self._operation_lock.locked() and time.monotonic() < deadline:
            time.sleep(0.05)
        owned_identity = self._owned_identity()
        current_identity = self._get_player_identity()
        return owned_identity is not None and (
            current_identity == owned_identity or _is_started_windows_player(current_identity)
        )
