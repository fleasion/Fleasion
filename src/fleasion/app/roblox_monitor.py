"""Roblox process monitoring and launch lifecycle handling."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from fleasion.config.types import ProxyMode
from fleasion.localization import tr
from fleasion.proxy.system.roblox_ca import check_and_patch_running_roblox_ca
from fleasion.utils import (
    delete_cache,
    get_roblox_player_exe_path,
    get_roblox_process_identity,
    get_roblox_studio_exe_path,
    is_roblox_running,
    is_studio_running,
    log_buffer,
    run_in_thread,
)
from fleasion.utils.linux.client_keys import (
    ROSEMARY_CLIENT_KEYS,
    LinuxClientKey,
    LinuxClientRuntime,
    RosemaryProxyStatus,
)
from fleasion.utils.linux.client_registry import (
    CORDIAL_CLIENT,
    MOCKTAIL_CLIENT,
    NIGHTCAP_CLIENT,
    LinuxClientInstallation,
    running_sober_launchers,
    running_sober_players,
    sober_flatpak_session_identity,
)
from fleasion.utils.linux.desktop import (
    get_selected_linux_client_installation,
    is_roblox_running as is_linux_client_running,
    mocktail_proxy_environment,
    native_proxy_environment,
    rosemary_proxy_environment,
    selected_linux_client_app_id,
    selected_linux_client_display_name,
)
from fleasion.utils.linux.launch.cordial_interceptor import (
    CordialLaunchInterceptor,
    cordial_engine_executable,
)
from fleasion.utils.linux.launch.flatpak_replay import (
    COMMUNITY_CLIENT_KEYS,
    capture_community_flatpak_launches,
    flatpak_community_scopes,
    replay_community_flatpak_launch,
)
from fleasion.utils.linux.launch.mocktail_interceptor import MocktailLaunchInterceptor
from fleasion.utils.linux.launch.rosemary_interceptor import (
    RosemaryLaunchInterceptor,
    RosemaryLaunchSnapshot,
)
from fleasion.utils.linux.launch.sober_replay import (
    SoberLaunchSnapshot,
    capture_sober_launch,
    replay_sober_launch,
)
from fleasion.utils.windows.env_proxy_players import monitor_player_pid
lazy from fleasion.utils.linux import desktop as platform_linux

if sys.platform == 'darwin':
    from fleasion.utils.macos.desktop import (
        MacOSRobloxUriInterceptor as _MacOSRobloxUriInterceptor,
    )
else:
    _MacOSRobloxUriInterceptor = None

if sys.platform == 'win32':
    from fleasion.utils.windows import desktop as _platform_windows
else:
    _platform_windows = None

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.config.app_config import AppConfig
    from fleasion.modifications import ModificationManager
    from fleasion.proxy.master import ProxyMaster
    from fleasion.proxy.runtime.env_lifecycle import EnvProxyLifecycleController
    from fleasion.utils.macos.desktop import (
        MacOSRobloxPlayerLaunch,
        MacOSRobloxUriInterceptor,
    )


_ADDITIONAL_PLAYER_RELAUNCH_SECONDS = 5.0
_MACOS_PLAIN_LAUNCH_CLASSIFICATION_SECONDS = 2.0


class RobloxExitMonitor(QObject):
    """Monitors Roblox process and triggers cache deletion on exit."""

    _studio_detected = Signal()
    player_status_changed = Signal(
        bool
    )  # Emitted when RobloxPlayerBeta opens/closes (True = running)

    def __init__(
        self,
        app_config: AppConfig,
        proxy_master: ProxyMaster | None = None,
        mod_manager: ModificationManager | None = None,
        env_lifecycle: EnvProxyLifecycleController | None = None,
    ) -> None:
        super().__init__()
        self.app_config = app_config
        self._proxy_master = proxy_master
        self._mod_manager = mod_manager
        self.env_lifecycle = env_lifecycle
        self._status_lock = threading.Lock()
        self._linux_auto_observed_running: bool | None = None
        adopted_running = bool(env_lifecycle and env_lifecycle.owns_player)
        self.was_running = False
        self._player_was_running = False
        self._checked_players_before = False

        # Players open before Fleasion that the user wants reopened, one at a time
        self._reopen_pids: set[int] = set()

        if adopted_running:
            self.mark_player_running_at_startup()
        self._suppress_next_player_exit_cache_delete = False
        self._windows_cache_exit_pending = False
        self._mocktail_replay_suppress_until = 0.0
        self._sober_replay_suppress_until = 0.0
        self._sober_handoff_until = 0.0
        self._community_handoff: tuple[str, float] | None = None
        self._stud_relaunch_suppress_until = 0.0
        self._community_preexisting_scopes = (
            {
                descriptor.key: flatpak_community_scopes(
                    LinuxClientInstallation(descriptor, descriptor.paths(), None)
                )
                for descriptor in (MOCKTAIL_CLIENT, NIGHTCAP_CLIENT, CORDIAL_CLIENT)
            }
            if sys.platform.startswith('linux') and proxy_master is not None
            else {}
        )
        # Never forcibly restart Sober instances predating this Fleasion monitor
        self._sober_preexisting_scope = (
            sober_flatpak_session_identity()
            if sys.platform.startswith('linux') and proxy_master is not None
            else None
        )
        self._sober_preexisting_ambiguous = bool(
            sys.platform.startswith('linux')
            and proxy_master is not None
            and self._sober_preexisting_scope is None
            and (running_sober_launchers() or running_sober_players())
        )
        self._studio_was_running = False
        self._studio_notified = False
        self._studio_suppress_session = False
        self._macos_uri_interceptor: MacOSRobloxUriInterceptor | None = None
        self._macos_plain_launch_lock = threading.Lock()
        self._macos_plain_launches: dict[int, Path] = {}
        self._rosemary_launch_interceptor: RosemaryLaunchInterceptor | None = None
        self._mocktail_launch_interceptor: MocktailLaunchInterceptor | None = None
        self._cordial_launch_interceptor: CordialLaunchInterceptor | None = None
        if (
            sys.platform.startswith('linux')
            and proxy_master is not None
            and callable(getattr(proxy_master, 'roblox_env_proxy_url', None))
            and callable(getattr(proxy_master, 'wait_for_env_proxy_ready', None))
        ):
            self._rosemary_launch_interceptor = RosemaryLaunchInterceptor(
                is_armed=self._rosemary_uri_interception_armed,
                proxy_url=proxy_master.roblox_env_proxy_url,
                proxy_environment=rosemary_proxy_environment,
                on_unproxied=self._handle_rosemary_unproxied if env_lifecycle is not None else None,
            )
            self._rosemary_launch_interceptor.start()
            self._mocktail_launch_interceptor = MocktailLaunchInterceptor(
                is_armed=self._mocktail_interception_armed,
                proxy_url=proxy_master.roblox_env_proxy_url,
                proxy_environment=mocktail_proxy_environment,
                on_replay=self._note_mocktail_replay,
                executable=lambda: (
                    installation.executable
                    if (
                        (installation := proxy_master.linux_client.installation) is not None
                        and installation.client.runtime is LinuxClientRuntime.NATIVE
                    )
                    else None
                ),
            )
            self._mocktail_launch_interceptor.start()
            self._cordial_launch_interceptor = CordialLaunchInterceptor(
                is_armed=self._cordial_interception_armed,
                proxy_url=proxy_master.roblox_env_proxy_url,
                proxy_environment=native_proxy_environment,
                executable=lambda: cordial_engine_executable(
                    installation.executable
                    if (
                        (installation := proxy_master.linux_client.installation) is not None
                        and installation.key is LinuxClientKey.CORDIAL
                        and installation.client.runtime is LinuxClientRuntime.NATIVE
                    )
                    else None
                ),
                on_replay=self._note_mocktail_replay,
            )
            self._cordial_launch_interceptor.start()
        macos_env_proxy_enabled = (
            sys.platform == 'darwin'
            and env_lifecycle is not None
            and proxy_master is not None
            and app_config.settings.proxy_mode is ProxyMode.ENV
            and app_config.settings.proxy_features_enabled
        )
        if (
            macos_env_proxy_enabled
            and _MacOSRobloxUriInterceptor is not None
            and callable(getattr(proxy_master, 'wait_for_env_proxy_ready', None))
        ):
            try:
                self._macos_uri_interceptor = _MacOSRobloxUriInterceptor(
                    is_armed=self._macos_uri_interception_armed,
                    on_intercepted=self._handle_macos_uri_interception,
                )
                self._macos_uri_interceptor.start()
            except (
                AttributeError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
            ) as exc:
                log_buffer.log(
                    'Launcher',
                    f'Could not start macOS Roblox URI watcher: {type(exc).__name__}: {exc}',
                )
        self._studio_detected.connect(self._on_studio_detected)

    def mark_player_running_at_startup(self) -> None:
        """Record a Player that was already running before monitoring began."""
        self.was_running = True
        self._player_was_running = True
        if _platform_windows is not None:
            players = _platform_windows.env_proxy_players
            players.leave(players.find_new())

    def is_player_running(self) -> bool:
        """Return whether Roblox Player is currently running."""
        return is_roblox_running()

    def stop(self) -> None:
        """Release the macOS URI watcher during normal application shutdown."""
        with self._macos_plain_launch_lock:
            self._macos_plain_launches.clear()
        interceptor = self._macos_uri_interceptor
        if interceptor is not None:
            interceptor.stop()
        if self._rosemary_launch_interceptor is not None:
            self._rosemary_launch_interceptor.stop()
        if self._mocktail_launch_interceptor is not None:
            self._mocktail_launch_interceptor.stop()
        if self._cordial_launch_interceptor is not None:
            self._cordial_launch_interceptor.stop()

    def _rosemary_uri_interception_armed(self) -> bool:
        """Only replay Player after the Rosemary proxy is actually listening."""
        master = self._proxy_master
        if (
            master is None
            or self.app_config.settings.proxy_mode is not ProxyMode.ENV
            or not self.app_config.settings.proxy_features_enabled
            or master.linux_client.key not in ROSEMARY_CLIENT_KEYS
        ):
            return False
        return master.wait_for_env_proxy_ready(timeout=0.0)

    def _handle_rosemary_unproxied(self, snapshot: RosemaryLaunchSnapshot) -> bool:
        """Serialize fast Rosemary interception with the ordinary Player lifecycle."""
        lifecycle = self.env_lifecycle
        if lifecycle is None or not self._rosemary_uri_interception_armed():
            return False
        selected = get_selected_linux_client_installation()
        if selected is None or selected.app_bundle != snapshot.session.bundle:
            return False
        return lifecycle.handle_adopted_player_launch(
            snapshot.session.bundle / 'Contents/MacOS/RobloxPlayer'
        )

    def _note_mocktail_replay(self) -> None:
        """Skip automatic cache deletion during deliberate Player replacement."""
        self._mocktail_replay_suppress_until = time.monotonic() + 4.0

    def _mocktail_interception_armed(self) -> bool:
        master = self._proxy_master
        return bool(
            master is not None
            and self.app_config.settings.proxy_mode is ProxyMode.ENV
            and self.app_config.settings.proxy_features_enabled
            and master.linux_client.key in {LinuxClientKey.MOCKTAIL, LinuxClientKey.NIGHTCAP}
            and (installation := get_selected_linux_client_installation()) is not None
            and installation.client.runtime is LinuxClientRuntime.NATIVE
            and master.wait_for_env_proxy_ready(timeout=0.0)
        )

    def _cordial_interception_armed(self) -> bool:
        master = self._proxy_master
        return bool(
            master is not None
            and self.app_config.settings.proxy_mode is ProxyMode.ENV
            and self.app_config.settings.proxy_features_enabled
            and master.linux_client.key is LinuxClientKey.CORDIAL
            and (installation := get_selected_linux_client_installation()) is not None
            and installation.client.runtime is LinuxClientRuntime.NATIVE
            and master.wait_for_env_proxy_ready(timeout=0.0)
        )

    def _macos_uri_interception_armed(self) -> bool:
        """Return whether it is safe to stop and replay a browser URI launch."""
        if sys.platform != 'darwin' or self._proxy_master is None or self.env_lifecycle is None:
            return False
        if self.app_config.settings.macos_rosemary_enabled:
            # Browser/deeplink replay is not implemented for pinned Rosemary.
            return False
        if (
            self.app_config.settings.proxy_mode is not ProxyMode.ENV
            or not self.app_config.settings.proxy_features_enabled
            or self.env_lifecycle.owns_player
            or self.env_lifecycle.operation_in_progress
        ):
            return False
        ready = getattr(self._proxy_master, 'wait_for_env_proxy_ready', None)
        if not callable(ready):
            return False
        try:
            return bool(ready(timeout=0.0))
        except OSError, RuntimeError, TypeError, ValueError:
            return False

    def _handle_macos_uri_interception(self, launch: MacOSRobloxPlayerLaunch, target: str) -> None:
        """Run after the watcher has already SIGKILLed the original Player."""
        if self.env_lifecycle is None:
            return
        lifecycle = self.env_lifecycle
        with self._macos_plain_launch_lock:
            self._macos_plain_launches.pop(int(launch.pid), None)
        self._relaunch_keeping_cache(
            lambda: lifecycle.handle_intercepted_player_launch(Path(launch.executable_path), target)
        )

    def _relaunch_keeping_cache(self, relaunch: Callable[[], bool]) -> None:
        """Replace the running Player without its exit clearing the cache."""
        self._suppress_next_player_exit_cache_delete = True
        try:
            relaunch()
        finally:
            # The checks can miss a short gap, and what they missed must not
            # excuse the next real exit
            with self._status_lock:
                self._suppress_next_player_exit_cache_delete = False

    def _relaunch_through_stud(self, lifecycle: EnvProxyLifecycleController) -> None:
        """Restart Stud's Player through its own launcher in the background."""
        exe_path = get_roblox_player_exe_path()
        run_in_thread(self._relaunch_keeping_cache)(
            lambda: lifecycle.handle_player_launch(exe_path)
        )

    def _schedule_macos_plain_launch_fallback(self, exe_path: Path) -> None:
        """Keep ordinary Dock/Finder launches on the existing Env Proxy path."""
        if self._macos_uri_interceptor is None:
            return
        identity = get_roblox_process_identity()
        if not isinstance(identity, tuple) or not identity:
            return
        try:
            pid = int(identity[0])
        except TypeError, ValueError:
            return
        with self._macos_plain_launch_lock:
            if pid in self._macos_plain_launches:
                return
            self._macos_plain_launches[pid] = Path(exe_path)

        def _fallback() -> None:
            time.sleep(_MACOS_PLAIN_LAUNCH_CLASSIFICATION_SECONDS)
            with self._macos_plain_launch_lock:
                pending_exe = self._macos_plain_launches.pop(pid, None)
            if pending_exe is None or self.env_lifecycle is None:
                return
            if (
                self._macos_uri_interceptor is not None
                and self._macos_uri_interceptor.has_claimed_pid(pid)
            ):
                return
            current_identity = get_roblox_process_identity()
            if not isinstance(current_identity, tuple) or not current_identity:
                return
            try:
                if int(current_identity[0]) != pid:
                    return
            except TypeError, ValueError:
                return
            if not self._macos_uri_interception_armed():
                return
            lifecycle = self.env_lifecycle
            self._relaunch_keeping_cache(lambda: lifecycle.handle_player_launch(pending_exe))

        threading.Thread(
            target=_fallback,
            name='FleasionMacOSPlainLaunchFallback',
            daemon=True,
        ).start()

    @run_in_thread
    def check_roblox_status(self) -> None:
        """Coalesce timer ticks so process edges are handled exactly once."""
        if not self._status_lock.acquire(blocking=False):
            return
        try:
            self._check_roblox_status_locked()
        finally:
            self._status_lock.release()

    def _handle_player_launch_detected(self) -> None:
        if sys.platform.startswith('linux'):  # ruff: ignore[too-many-nested-blocks]
            exe_path = Path(selected_linux_client_app_id())
            if self._mod_manager is not None:
                self._mod_manager.refresh_roblox_dirs(reapply_if_changed=True)
            proxy_features_enabled = self.app_config.settings.proxy_features_enabled
            if (
                self.app_config.settings.proxy_mode is ProxyMode.ENV
                and self._proxy_master is not None
                and proxy_features_enabled
            ):
                if self.env_lifecycle is not None:
                    selected = get_selected_linux_client_installation()
                    if selected is not None and getattr(selected, 'stud_managed', False):
                        url = self._proxy_master.roblox_env_proxy_url()
                        if (
                            platform_linux.running_rosemary_proxy_status(url)
                            is not RosemaryProxyStatus.CONFIGURED
                        ):
                            if time.monotonic() >= self._stud_relaunch_suppress_until:
                                self._stud_relaunch_suppress_until = time.monotonic() + 20.0
                                self._relaunch_through_stud(self.env_lifecycle)
                            else:
                                log_buffer.log(
                                    'Launcher',
                                    'Stud still lacks verified proxy routing after a recent '
                                    'relaunch; refusing an automatic restart loop',
                                )
                        else:
                            run_in_thread(self.env_lifecycle.handle_adopted_player_launch)(
                                get_roblox_player_exe_path()
                            )
                    else:
                        run_in_thread(self.env_lifecycle.handle_adopted_player_launch)(exe_path)
            elif self._proxy_master is not None and proxy_features_enabled:
                run_in_thread(self._proxy_master.ca_guard.refresh_and_restart)(exe_path)
            elif self._proxy_master is None and proxy_features_enabled:
                run_in_thread(check_and_patch_running_roblox_ca)(exe_path)
            elif not proxy_features_enabled:
                log_buffer.log(
                    'Certificate',
                    f'{selected_linux_client_display_name()} launch detected: proxy features '
                    'disabled, skipping proxy CA refresh',
                )
        else:
            exe_path = get_roblox_player_exe_path()
            if exe_path is None:
                # Process may still be initializing — retry for up to 10 s
                for _ in range(10):
                    time.sleep(1.0)
                    exe_path = get_roblox_player_exe_path()
                    if exe_path is not None:
                        break
            if exe_path is not None:
                proxy_features_enabled = self.app_config.settings.proxy_features_enabled
                if self._mod_manager is not None:
                    self._mod_manager.refresh_roblox_dirs(reapply_if_changed=True)
                if (
                    sys.platform == 'win32'
                    and self.app_config.settings.proxy_mode is ProxyMode.ENV
                    and self._proxy_master is not None
                    and proxy_features_enabled
                ):
                    platform_windows = _platform_windows
                    if platform_windows is None:
                        log_buffer.log(
                            'Launcher',
                            'Windows platform support is unavailable; leaving Player untouched',
                        )
                        return

                    if platform_windows.is_roblox_gdk_exe_path(exe_path):
                        gdk_env_proxy_armed = (
                            platform_windows.is_roblox_gdk_env_proxy_armed()
                            or platform_windows.is_gdk_env_proxy_activation_in_progress()
                        )
                        if gdk_env_proxy_armed and self.env_lifecycle is not None:
                            log_buffer.log(
                                'Launcher',
                                'Xbox/GDK Env Proxy package activation supplied the '
                                'initial Player; handing it to Env Proxy lifecycle monitoring',
                            )
                            run_in_thread(self.env_lifecycle.handle_adopted_player_launch)(exe_path)
                        else:
                            log_buffer.log(
                                'Launcher',
                                'Xbox/GDK Env Proxy package activation is unavailable; '
                                'leaving the initial package Player untouched',
                            )
                    elif platform_windows.is_env_proxy_relaunched_player_running():
                        log_buffer.log(
                            'Launcher',
                            'Roblox Env Proxy Player already running; skipping duplicate launch handling',
                        )
                    elif self.env_lifecycle is not None:
                        # The lifecycle's bounded relaunch window classifies sampled exits
                        # An unsampled handoff must not suppress the next genuine exit
                        run_in_thread(self._proxy_new_windows_players)(
                            exe_path, platform_windows.env_proxy_players.find_new()
                        )
                elif (
                    self.app_config.settings.proxy_mode is ProxyMode.ENV
                    and self._proxy_master is not None
                    and proxy_features_enabled
                ):
                    if self.env_lifecycle is not None:
                        if sys.platform == 'darwin':
                            self._schedule_macos_plain_launch_fallback(exe_path)
                        else:
                            run_in_thread(self.env_lifecycle.handle_player_launch)(exe_path)
                elif self._proxy_master is not None and proxy_features_enabled:
                    run_in_thread(self._proxy_master.ca_guard.refresh_and_restart)(exe_path)
                elif self._proxy_master is None and proxy_features_enabled:
                    run_in_thread(check_and_patch_running_roblox_ca)(exe_path)
                elif not proxy_features_enabled:
                    log_buffer.log(
                        'Certificate',
                        'Roblox launch detected: proxy features disabled, skipping proxy CA refresh',
                    )
            else:
                log_buffer.log(
                    'Certificate',
                    'Roblox launch detected but could not resolve exe path for CA check',
                )

    def _handle_additional_windows_player(self) -> None:
        """Send a Player that started beside a running one through Env Proxy too."""
        if sys.platform != 'win32' or _platform_windows is None or self.env_lifecycle is None:
            return
        players = _platform_windows.env_proxy_players
        new_pids = players.find_new()
        if not new_pids or self.env_lifecycle.operation_in_progress:
            return

        if not self._env_proxy_enabled():
            players.leave(new_pids)
            return

        # Finishing another launch must not restart a Player that waited for it
        too_late = self._leave_players_in_a_game(new_pids)
        if too_late == new_pids:
            return
        log_buffer.log('Launcher', 'Another Roblox Player started; routing it through Env Proxy')
        run_in_thread(self._proxy_new_windows_players)(
            get_roblox_player_exe_path(), new_pids - too_late
        )

    def _env_proxy_enabled(self) -> bool:
        settings = self.app_config.settings
        return settings.proxy_mode is ProxyMode.ENV and settings.proxy_features_enabled

    def _leave_players_in_a_game(self, new_pids: set[int]) -> set[int]:
        """Leave alone, and return, the Players that have had time to join a game."""
        if _platform_windows is None:
            return set()

        # Windows reuses the PIDs of closed Players
        self._reopen_pids &= new_pids
        too_late = {
            pid
            for pid in new_pids - self._reopen_pids
            if _platform_windows.player_age_seconds(pid) > _ADDITIONAL_PLAYER_RELAUNCH_SECONDS
        }
        _platform_windows.env_proxy_players.leave(too_late)
        return too_late

    def _sort_players_open_before_fleasion(self) -> None:
        """Reopen the Players that are in a game already, or leave them alone."""
        if (
            sys.platform != 'win32'
            or _platform_windows is None
            or self.env_lifecycle is None
            or not self._env_proxy_enabled()
        ):
            return
        new_pids = _platform_windows.env_proxy_players.find_new()
        if self.app_config.settings.close_scraped_games_on_open:
            self._reopen_pids = new_pids
        elif self._leave_players_in_a_game(new_pids):
            log_buffer.log(
                'Launcher',
                'Roblox was already open when Fleasion started; it does not go through '
                'Fleasion until it is reopened',
            )

    def _proxy_new_windows_players(
        self, exe_path: Path | None, candidates: set[int] | None = None
    ) -> None:
        """Relaunch one new Player through Env Proxy, trying each only once."""
        if (
            sys.platform != 'win32'
            or _platform_windows is None
            or self.env_lifecycle is None
            or self.env_lifecycle.operation_in_progress
        ):
            return
        players = _platform_windows.env_proxy_players
        new_pids = players.find_new()
        if candidates is not None:
            new_pids.intersection_update(candidates)
        if not new_pids:
            return

        # Do not let a later process scan substitute a different Player during preparation
        target = min(new_pids)
        if len(new_pids) > 1:
            # When a launcher and its child are already visible, start with the launcher
            roots = {pid for pid in new_pids if players.parent_pid(pid) not in new_pids}
            target = min(roots, default=target)
        with monitor_player_pid.set(target):
            if self.env_lifecycle.handle_player_launch(exe_path):
                return

        # A failure before any Player was tried would stop the others as well
        if new_pids <= players.find_new():
            players.leave(new_pids)

    @run_in_thread
    def relaunch_running_players(self) -> None:
        """Send the Players already open through Env Proxy, once the user turns it on."""
        if self.env_lifecycle is None or not self.is_player_running():
            return
        if sys.platform.startswith('linux'):
            exe_path = Path(selected_linux_client_app_id())
        else:
            exe_path = get_roblox_player_exe_path()
        if sys.platform != 'win32' or _platform_windows is None:
            self.env_lifecycle.handle_player_launch(exe_path)
            return

        # A status check in between would leave them as they are again
        with self._status_lock:
            _platform_windows.env_proxy_players.forget_handled()
            for _ in _platform_windows.env_proxy_players.find_new():
                self._proxy_new_windows_players(exe_path)

    def _sync_linux_auto_hosts_client(self, selected: LinuxClientInstallation) -> bool:
        """Retarget Hosts TLS recovery for Auto without recycling the port-443 helper."""
        proxy = self._proxy_master
        if proxy is None or not proxy.wait_for_hosts_proxy_ready(timeout=0.0):
            return False
        if self.env_lifecycle is not None and self.env_lifecycle.operation_in_progress:
            return False

        pending_sober: SoberLaunchSnapshot | None = None
        if selected.key is LinuxClientKey.SOBER:
            pending_sober = capture_sober_launch()
            if pending_sober is not None and (
                pending_sober.scope == self._sober_preexisting_scope
                or self._sober_preexisting_ambiguous
            ):
                # Never restart an instance that predates this monitor.
                pending_sober = None

        replay_needed = bool(
            selected.key is LinuxClientKey.SOBER
            and pending_sober is not None
            and not proxy.linux_client.hosts_keylog_active
        )
        if not proxy.switch_linux_hosts_splice_client(selected, replay_sober=replay_needed):
            return False
        if selected.key is LinuxClientKey.SOBER:
            if (
                replay_needed
                and pending_sober is not None
                and proxy.linux_client.hosts_keylog_active
            ):
                # A live Flatpak cannot inherit the new SSLKEYLOGFILE override.
                # Replay only its verified generation after the backend is ready.
                self._sober_replay_suppress_until = time.monotonic() + 5.0
                if replay_sober_launch(pending_sober):
                    self._sober_handoff_until = time.monotonic() + 10.0
                    proxy.rearm_custom_fflag_delivery_for_player_launch()
                    self._player_was_running = False
                    self.was_running = False
                    self._linux_auto_observed_running = None
                    return False
            if not proxy.linux_client.hosts_keylog_active:
                log_buffer.log(
                    'Launcher',
                    'Auto Hosts now targets Sober; the already-running instance cannot '
                    'inherit a newly armed native TLS key log without a safe launch replay',
                )
        return True

    def _sync_linux_auto_proxy_client(self) -> bool:  # ruff: ignore[too-many-return-statements]
        """Re-arm Env Proxy when Auto detects a newly running Linux client.

        A Flatpak process already running cannot inherit a newly installed
        override. Do not misclassify that existing process as Env-proxied.
        """
        proxy = self._proxy_master
        if (
            not sys.platform.startswith('linux')
            or proxy is None
            or not getattr(proxy, 'is_running', False)
        ):
            return True
        if (
            self.app_config.settings.linux_client != 'auto'
            or self.app_config.settings.proxy_mode not in ProxyMode
            or not self.app_config.settings.proxy_features_enabled
        ):
            return True
        selected = get_selected_linux_client_installation()
        if selected is None:
            return True
        if (
            selected.key is not LinuxClientKey.SOBER
            and proxy.linux_client.key is LinuxClientKey.SOBER
            and time.monotonic() < self._sober_handoff_until
        ):
            # The replacement Flatpak launcher has not appeared yet
            # Do not bounce the proxy back to Rosemary during this handoff
            return False
        handoff = self._community_handoff
        if (
            handoff is not None
            and selected.key != handoff[0]
            and proxy.linux_client.key == handoff[0]
            and time.monotonic() < handoff[1]
        ):
            # The newly replayed Flatpak is not visible yet; retain its proxy
            return False
        self._linux_auto_observed_running = is_linux_client_running(selected)
        if selected.key is LinuxClientKey.SOBER and self._linux_auto_observed_running:
            self._sober_handoff_until = 0.0
        if handoff is not None and selected.key == handoff[0] and self._linux_auto_observed_running:
            self._community_handoff = None
        if not self._linux_auto_observed_running:
            if (
                self.app_config.settings.proxy_mode is ProxyMode.HOSTS
                and selected.key == proxy.linux_client.key is LinuxClientKey.SOBER
                and not proxy.linux_client.hosts_keylog_active
            ):
                # A preexisting Sober couldn't inherit the override while
                # running. Arm it now for the NEXT Sober launch.
                proxy.arm_linux_hosts_sober_keylog_if_idle()
            return True
        if selected.key == proxy.linux_client.key:
            if (
                self.app_config.settings.proxy_mode is ProxyMode.HOSTS
                and selected.key is LinuxClientKey.SOBER
                and not proxy.linux_client.hosts_keylog_active
                and not self._sober_preexisting_ambiguous
            ):
                candidate = capture_sober_launch()
                if candidate is not None and candidate.scope != self._sober_preexisting_scope:
                    # The first detection may precede Flatpak's complete
                    # launcher metadata; replay the verified generation once
                    # it becomes available, without changing backend again.
                    return self._sync_linux_auto_hosts_client(selected)
            return True
        if self.app_config.settings.proxy_mode is ProxyMode.HOSTS:
            return self._sync_linux_auto_hosts_client(selected)
        # Capture one-time launch arguments before reconfiguring the proxy
        # Flatpak overrides only affect a process started after they are armed
        pending_sober: SoberLaunchSnapshot | None = None
        if selected.key is LinuxClientKey.SOBER:
            pending_sober = capture_sober_launch()
            if pending_sober is not None and (
                pending_sober.scope == self._sober_preexisting_scope
                or self._sober_preexisting_ambiguous
            ):
                pending_sober = None
        pending_community = ()
        if (
            selected.key in COMMUNITY_CLIENT_KEYS
            and selected.client.runtime is LinuxClientRuntime.FLATPAK
            and callable(getattr(proxy, 'roblox_env_proxy_url', None))
        ):
            preexisting = self._community_preexisting_scopes.get(selected.key, frozenset())
            pending_community = tuple(
                snapshot
                for snapshot in capture_community_flatpak_launches(
                    selected, proxy_url=proxy.roblox_env_proxy_url()
                )
                if snapshot.scope not in preexisting and not snapshot.already_proxied
            )
        if not proxy.wait_for_env_proxy_ready(timeout=0.0):
            # The initial owner may still be starting; retry on the next poll
            return False
        lifecycle = self.env_lifecycle
        if lifecycle is not None and lifecycle.operation_in_progress:
            return False

        previous = proxy.linux_client.key
        log_buffer.log(
            'Launcher',
            f'Auto detected {selected.display_name} while Env Proxy targeted '
            f'{previous or "no client"}; switching proxy ownership',
        )
        if lifecycle is not None:
            lifecycle.note_unexpected_player_exit()
        proxy.stop()
        proxy.start()
        if (
            not proxy.wait_for_env_proxy_ready(timeout=15.0)
            or proxy.linux_client.key != selected.key
        ):
            log_buffer.log(
                'Launcher',
                f'Auto could not finish switching Env Proxy to {selected.display_name}',
            )
            return False

        if (
            pending_sober is not None
            and proxy.linux_client.sober_env_proxy_override_active
            and proxy.linux_client.key is LinuxClientKey.SOBER
        ):
            # Prevent an intentional handoff from triggering automatic cache cleanup
            self._sober_replay_suppress_until = time.monotonic() + 5.0
            if replay_sober_launch(pending_sober):
                self._sober_handoff_until = time.monotonic() + 10.0
                proxy.rearm_custom_fflag_delivery_for_player_launch()
                # The next poll sees the replacement as a new adopted Player
                self._player_was_running = False
                self.was_running = False
                self._linux_auto_observed_running = None
                return False

        if (
            pending_community
            and proxy.linux_client.env_proxy_override_key == selected.key
            and proxy.linux_client.key == selected.key
        ):
            replayed = False
            for snapshot in pending_community:
                # Avoid an automatic cache purge while Flatpak exits
                self._mocktail_replay_suppress_until = time.monotonic() + 5.0
                if replay_community_flatpak_launch(
                    selected, snapshot, proxy_url=proxy.roblox_env_proxy_url()
                ):
                    replayed = True
            if replayed:
                self._community_handoff = (selected.key, time.monotonic() + 10.0)
                proxy.rearm_custom_fflag_delivery_for_player_launch()
                self._player_was_running = False
                self.was_running = False
                self._linux_auto_observed_running = None
                return False

        # Stud must be restarted through its own launcher, even when Auto
        # switches to Stud after an unrelated client was previously selected
        if (
            getattr(selected, 'stud_managed', False)
            and lifecycle is not None
            and platform_linux.running_rosemary_proxy_status(proxy.roblox_env_proxy_url())
            is not RosemaryProxyStatus.CONFIGURED
        ):
            if time.monotonic() >= self._stud_relaunch_suppress_until:
                self._stud_relaunch_suppress_until = time.monotonic() + 20.0
                self._player_was_running = True
                self.was_running = True
                self._relaunch_through_stud(lifecycle)
            return False

        # A preexisting process cannot inherit a newly armed Flatpak override
        # Do not claim ownership unless the replacement was successfully launched
        was_running = self._player_was_running
        self._player_was_running = True
        self.was_running = True
        if not was_running:
            player_running = True
            self.player_status_changed.emit(player_running)
            proxy.set_roblox_player_running(player_running)
        if self._mod_manager is not None:
            self._mod_manager.refresh_roblox_dirs(reapply_if_changed=True)
        if selected.key in ROSEMARY_CLIENT_KEYS and lifecycle is not None:
            run_in_thread(lifecycle.handle_adopted_player_launch)(get_roblox_player_exe_path())
            return True
        log_buffer.log(
            'Launcher',
            f'Auto Env Proxy now targets {selected.display_name}; relaunch an '
            'already-running Player to inherit its newly armed proxy settings',
        )
        return True

    def _check_roblox_status_locked(self) -> None:
        """Check if Roblox has exited and trigger cache deletion if needed."""
        self._linux_auto_observed_running = None
        if not self._sync_linux_auto_proxy_client():
            return
        # Sample lifecycle completion before checking Player liveness so a handoff
        # cannot finish between a down sample and the completion check
        pending_windows_exit_ready = (
            self._windows_cache_exit_pending
            and self.env_lifecycle is not None
            and not self.env_lifecycle.operation_in_progress
        )
        # Reuse the Auto detection from this tick instead of rescanning /proc
        is_running = (
            self._linux_auto_observed_running
            if self._linux_auto_observed_running is not None
            else is_roblox_running()
        )
        player_status_observed_at = time.monotonic()
        intentional_player_exit = False

        # Roblox Player: player status changed signal
        if self._player_was_running != is_running:
            self.player_status_changed.emit(is_running)
            if self._proxy_master is not None:
                self._proxy_master.set_roblox_player_running(is_running)
            if self._player_was_running and not is_running and self.env_lifecycle is not None:
                intentional_player_exit = self.env_lifecycle.consume_intentional_player_exit(
                    player_status_observed_at
                )
                if not intentional_player_exit:
                    self.env_lifecycle.note_unexpected_player_exit()

        first_check = not self._checked_players_before
        self._checked_players_before = True

        # Roblox Player: launch detection - check CA cert on new launch
        if not self._player_was_running and is_running:
            if first_check:
                self._sort_players_open_before_fleasion()
            self._handle_player_launch_detected()
        elif is_running:
            self._handle_additional_windows_player()
        self._player_was_running = is_running

        # Roblox Player: auto cache deletion on exit
        if self.app_config.settings.auto_delete_cache_on_exit:
            if is_running:
                self._windows_cache_exit_pending = False
            elif pending_windows_exit_ready:
                # No replacement survived the completed handoff
                self._windows_cache_exit_pending = False
                if self.env_lifecycle is not None:
                    self.env_lifecycle.note_unexpected_player_exit()
                log_buffer.log('Cache', 'Roblox remained closed after relaunch; deleting cache...')
                run_in_thread(self._delete_cache_background)()
            elif self.was_running and not is_running:
                if sys.platform == 'win32' and intentional_player_exit:
                    self._windows_cache_exit_pending = True
                    log_buffer.log('Cache', 'Waiting for Roblox relaunch before clearing cache')
                elif (
                    intentional_player_exit
                    or self._suppress_next_player_exit_cache_delete
                    or time.monotonic() < self._mocktail_replay_suppress_until
                    or time.monotonic() < self._sober_replay_suppress_until
                ):
                    self._suppress_next_player_exit_cache_delete = False
                    self._mocktail_replay_suppress_until = 0.0
                    log_buffer.log(
                        'Cache',
                        'Roblox exited during env-proxy relaunch; skipping auto cache deletion',
                    )
                else:
                    log_buffer.log('Cache', 'Roblox exited, deleting cache...')
                    run_in_thread(self._delete_cache_background)()
            self.was_running = is_running
        else:
            self.was_running = False
            self._windows_cache_exit_pending = False

        # Roblox Studio: Env Proxy deliberately leaves Studio untouched
        studio_running = is_studio_running()

        if not self._studio_was_running and studio_running:
            env_proxy_mode = self.app_config.settings.proxy_mode is ProxyMode.ENV
            if env_proxy_mode:
                log_buffer.log(
                    'Launcher',
                    'Studio launch detected in Env Proxy mode; leaving Studio untouched',
                )
                studio_exe_path = None
            else:
                studio_exe_path = get_roblox_studio_exe_path()
                if studio_exe_path is None:
                    for _ in range(10):
                        time.sleep(1.0)
                        studio_exe_path = get_roblox_studio_exe_path()
                        if studio_exe_path is not None:
                            break

            if (
                not env_proxy_mode
                and studio_exe_path is not None
                and self.app_config.settings.proxy_features_enabled
            ):
                if sys.platform == 'darwin':
                    log_buffer.log(
                        'Certificate',
                        'Studio launch detected on macOS: skipping proxy CA refresh',
                    )
                else:
                    run_in_thread(check_and_patch_running_roblox_ca)(studio_exe_path)
            elif not env_proxy_mode and studio_exe_path is not None:
                log_buffer.log(
                    'Certificate',
                    'Studio launch detected: proxy features disabled, skipping proxy CA refresh',
                )
            elif not env_proxy_mode:
                log_buffer.log(
                    'Certificate',
                    'Studio launch detected but could not resolve exe path for CA check',
                )

            if (
                not env_proxy_mode
                and not self._studio_suppress_session
                and not self._studio_notified
            ):
                self._studio_notified = True
                self._studio_detected.emit()

        if self._studio_was_running and not studio_running:
            self._studio_notified = False

        self._studio_was_running = studio_running

    def _on_studio_detected(self) -> None:
        """Show the Roblox Studio warning dialog (called on the main thread via signal)."""
        top = QApplication.topLevelWidgets()
        parent = next((w for w in top if w.isVisible()), None)
        on_top = any(
            w.isVisible() and bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            for w in top
        )
        dialog = QDialog(parent)
        if on_top:
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        dialog.setWindowTitle(tr('app.roblox_studio_detected'))

        layout = QVBoxLayout(dialog)
        layout.setSpacing(12)

        label = QLabel(tr('app.roblox_studio_is_currently_open_asset_modification'))
        label.setWordWrap(True)
        layout.addWidget(label)

        btn_layout = QHBoxLayout()
        suppress_btn = QPushButton(tr('app.don_t_show_for_session'))
        ok_btn = QPushButton(tr('app.ok'))
        ok_btn.setDefault(True)
        ok_btn.setFixedWidth(80)

        btn_layout.addWidget(suppress_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(ok_btn)
        layout.addLayout(btn_layout)

        ok_btn.clicked.connect(dialog.accept)

        def _suppress() -> None:
            self._studio_suppress_session = True
            dialog.accept()

        suppress_btn.clicked.connect(_suppress)
        dialog.exec()

    def _delete_cache_background(self) -> None:
        """Delete cache only after a stable exit, without closing a replacement Player."""
        # Sober's launcher hands over to its engine, which looks like an exit for a moment
        if sys.platform != 'win32':
            time.sleep(1.5)

        # A Player opened since the exit was noticed has to keep running with its cache
        for msg in delete_cache(terminate_running=False).messages:
            log_buffer.log('Cache', msg)
