"""The Linux Roblox client the proxy serves, and the overrides armed for it.

Linux clients run in Flatpak sandboxes, so the proxy reaches them through
Flatpak overrides: an explicit proxy URL in Env mode, and for Sober a native
TLS key log. Overrides outlive the process that set them, so the session
remembers exactly which ones it armed and clears only those.

Sober fetches its first ClientSettings with a pinned bootstrap client that
the proxy cannot intercept. Without a native key log, ClientSettings stays
tunneled until a delay after the engine starts has passed.
"""

from __future__ import annotations

import os
import threading
import time
from typing import TYPE_CHECKING, Final

from fleasion.proxy.roblox_hosts import CUSTOM_FFLAGS_INTERCEPT_HOSTS
from fleasion.proxy.system import host_os, roblox_installs
from fleasion.utils import log_buffer
from fleasion.utils.linux.client_keys import LinuxClientKey
lazy from fleasion.utils.linux import client_registry as linux_clients, desktop as platform_linux

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.utils.linux.client_registry import LinuxClientDescriptor, LinuxClientInstallation

# Bootstrap window kept tunneled when a descriptor does not name its own
DEFAULT_ROUTE_ARM_DELAY_SECONDS: Final = 30.0
_TIMER_POLL_SECONDS: Final = 0.25


def _boottime() -> float:
    """Seconds since boot, the clock Flatpak process start times use."""
    clock_id: object = getattr(time, 'CLOCK_BOOTTIME', None)
    if not isinstance(clock_id, int):
        return time.monotonic()
    return time.clock_gettime(clock_id)


class LinuxClientSession:
    """Selected Linux client state for one proxy run.

    Parameters
    ----------
    installation
        The configured client, or None when none is installed.
    """

    def __init__(self, installation: LinuxClientInstallation | None) -> None:
        self.installation = installation
        self.key: LinuxClientKey | None = installation.key if installation is not None else None

        # Overrides this session armed, so shutdown clears exactly those
        self.env_proxy_override_key: LinuxClientKey | None = None
        self.hosts_keylog_active = False

        # Whether Sober writes its TLS secrets, making ClientSettings safe at once
        self.native_keylog_armed = False

        self._timer_stop: threading.Event | None = None
        self._timer_thread: threading.Thread | None = None

    @classmethod
    def for_platform(cls) -> LinuxClientSession:
        """A session for the configured client, empty off Linux."""
        installation = (
            roblox_installs.selected_linux_client_installation() if host_os.IS_LINUX else None
        )
        return cls(installation)

    @property
    def sober_env_proxy_override_active(self) -> bool:
        return self.env_proxy_override_key is LinuxClientKey.SOBER

    def select(self, installation: LinuxClientInstallation) -> None:
        self.installation = installation
        self.key = installation.key

    def reselect(self) -> None:
        """Follow the configured client, keeping track of overrides already armed."""
        installation = roblox_installs.selected_linux_client_installation()
        self.installation = installation
        self.key = installation.key if installation is not None else None

    #
    # Client facts
    #

    def descriptor(self) -> LinuxClientDescriptor | None:
        if self.installation is not None:
            return self.installation.client
        if self.key is None:
            return None
        try:
            return linux_clients.get_linux_client(self.key)
        except ValueError:
            return None

    def route_delay(self) -> float:
        """How long after engine start ClientSettings stays tunneled."""
        descriptor = self.descriptor()
        if descriptor is None:
            return DEFAULT_ROUTE_ARM_DELAY_SECONDS
        return float(descriptor.clientsettings_route_delay_seconds)

    def passthrough_hosts(self) -> set[str]:
        """Bootstrap hosts the selected client must tunnel."""
        descriptor = self.descriptor()
        return set(descriptor.proxy_passthrough_hosts) if descriptor is not None else set()

    def env_proxy_excluded_hosts(self) -> set[str]:
        """Selected-client hosts that explicit mode must tunnel."""
        hosts = self.passthrough_hosts()
        descriptor = self.descriptor()
        route_delay = (
            descriptor.clientsettings_route_delay_seconds if descriptor is not None else 0.0
        )

        # Sober's pinned bootstrap fetch stays tunneled until the delay passes
        if route_delay > 0 and not self.native_keylog_armed:
            hosts.update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        return hosts

    #
    # Env mode override
    #

    def arm_env_proxy_override(self, proxy_url: str, *, splice: bool) -> bool:
        """Arm the explicit proxy for exactly the selected client."""
        client_key = self.key
        if client_key is None:
            log_buffer.log('Launcher', 'Cannot arm Linux Env Proxy: no client is selected')
            return False
        native_keylog = (
            client_key is LinuxClientKey.SOBER
            and splice
            and not os.environ.get('FLEASION_SPLICE_KEYLOG')
        )
        if native_keylog:
            armed = platform_linux.set_linux_client_env_proxy_override(
                proxy_url, client_key=client_key, sober_native_keylog=True
            )
        else:
            armed = platform_linux.set_linux_client_env_proxy_override(
                proxy_url, client_key=client_key
            )

        # Older Flatpak runtimes lack native key logging; keep the delayed routing
        if not armed and native_keylog:
            log_buffer.log(
                'Launcher',
                'Sober native TLS key logging unavailable; using delayed ClientSettings routing',
            )
            armed = platform_linux.set_linux_client_env_proxy_override(
                proxy_url, client_key=client_key
            )
            native_keylog = False
        if armed:
            self.env_proxy_override_key = client_key
            self.native_keylog_armed = native_keylog
        return bool(armed)

    def clear_env_proxy_override(self) -> bool:
        """Clear only the client override this session armed."""
        if self.env_proxy_override_key is None:
            return True
        if not platform_linux.clear_linux_client_env_proxy_override(
            client_key=self.env_proxy_override_key
        ):
            return False
        self.env_proxy_override_key = None
        self.native_keylog_armed = False
        return True

    #
    # Hosts mode Sober key log
    #

    def arm_hosts_sober_keylog(
        self,
        *,
        splice: bool,
        installation: LinuxClientInstallation | None = None,
        allow_running_for_replay: bool = False,
    ) -> bool:
        """Prepare Sober's native TLS secrets before its initial settings fetch.

        Env mode already does this in its Flatpak proxy override. Hosts File
        mode must arm SSLKEYLOGFILE independently; otherwise it misses the
        initial ClientSettings response and relies on unreliable memory scans
        during the later dynamic reload.
        """
        if installation is None:
            if self.key is not LinuxClientKey.SOBER:
                return False
            installation = self.installation
        if (
            not host_os.IS_LINUX
            or installation is None
            or installation.key is not LinuxClientKey.SOBER
            or not splice
            or os.environ.get('FLEASION_SPLICE_KEYLOG')
        ):
            return False
        if self.hosts_keylog_active:
            return True

        # Overrides only affect future launches, so a running Sober stays as it is
        if (
            platform_linux.linux_client_main_process(installation) is not None
            and not allow_running_for_replay
        ):
            log_buffer.log(
                'CustomFFlags',
                'Sober is already running; native TLS key logging needs a fresh launch',
            )
            return False
        if not platform_linux.arm_sober_native_keylog_override():
            log_buffer.log(
                'CustomFFlags',
                'Sober native TLS key logging unavailable in Hosts mode; '
                'retaining delayed ClientSettings routing',
            )
            return False
        self.hosts_keylog_active = True
        self.native_keylog_armed = True
        log_buffer.log(
            'CustomFFlags',
            'Sober native TLS key logging armed in Hosts mode; '
            'initial ClientSettings response can be intercepted',
        )
        return True

    def clear_hosts_sober_keylog(self) -> bool:
        if not self.hosts_keylog_active:
            return True
        if not platform_linux.clear_sober_native_keylog_override():
            return False
        self.hosts_keylog_active = False
        self.native_keylog_armed = False
        return True

    def cleanup(self) -> None:
        """Restore client state after any proxy shutdown path."""
        if host_os.IS_LINUX:
            self.clear_env_proxy_override()
            self.clear_hosts_sober_keylog()

    #
    # ClientSettings arm timer
    #

    def clientsettings_routes_ready(self) -> bool:
        """Whether intercepting the selected client's ClientSettings is safe now."""
        # Tests may switch one platform flag without clearing the host's own
        if not host_os.IS_LINUX or host_os.IS_WINDOWS or host_os.IS_MACOS:
            return True
        if self.native_keylog_armed or self.route_delay() <= 0:
            return True
        if self.installation is None:
            return False
        process = platform_linux.linux_client_main_process(self.installation)
        if process is None:
            return False
        return _boottime() - process[1] >= self.route_delay()

    def start_clientsettings_timer(self, on_ready_change: Callable[[bool], None]) -> None:
        """Report when ClientSettings interception becomes safe, per client launch."""
        installation = self.installation
        route_delay = self.route_delay()

        # A native key log, or no delay at all, needs no timer
        if self.native_keylog_armed or route_delay <= 0:
            return
        running = self._timer_thread is not None and self._timer_thread.is_alive()
        if not host_os.IS_LINUX or installation is None or running:
            return
        stop = self._timer_stop = threading.Event()
        self._timer_thread = threading.Thread(
            target=self._poll_clientsettings,
            args=(installation, route_delay, stop, on_ready_change),
            daemon=True,
            name='fleasion-linux-clientsettings-timer',
        )
        self._timer_thread.start()

    def stop_clientsettings_timer(self) -> None:
        if self._timer_stop is not None:
            self._timer_stop.set()
        if self._timer_thread is not None and self._timer_thread.is_alive():
            self._timer_thread.join(timeout=2.0)
        self._timer_stop = None
        self._timer_thread = None

    @staticmethod
    def _poll_clientsettings(
        installation: LinuxClientInstallation,
        route_delay: float,
        stop: threading.Event,
        on_ready_change: Callable[[bool], None],
    ) -> None:
        name = installation.display_name
        previous_process: tuple[int, float] | None = None
        previous_ready: bool | None = None
        while not stop.is_set():
            process = platform_linux.linux_client_main_process(installation)
            ready = process is not None and _boottime() - process[1] >= route_delay

            # A new engine process restarts the bootstrap window
            if process != previous_process:
                if process is None:
                    log_buffer.log(
                        'CustomFFlags',
                        f'{name} closed; Linux ClientSettings interception timer reset',
                    )
                else:
                    remaining = max(0.0, route_delay - (_boottime() - process[1]))
                    log_buffer.log(
                        'CustomFFlags',
                        f'Detected {name} engine; delaying Linux ClientSettings interception '
                        f'for {remaining:.0f} seconds to pass the pinned bootstrap fetch',
                    )
                previous_process = process

            if ready != previous_ready:
                if ready:
                    log_buffer.log(
                        'CustomFFlags',
                        'Linux ClientSettings interception armed; compatibility and custom '
                        f"FastFlags will arrive on {name}'s 120-second dynamic refresh",
                    )
                on_ready_change(ready)
                previous_ready = ready
            stop.wait(_TIMER_POLL_SECONDS)
