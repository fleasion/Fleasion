"""ProxyMaster: manages the lifecycle of the Fleasion proxy.

Interception strategy:
  1. Write hosts file entries pointing assetdelivery.roblox.com and
     Roblox CDN hosts at 127.0.0.1.  Roblox uses libcurl which honours
     the OS hosts file unconditionally (unlike WinINet PAC files).
  2. Run a direct TLS server on 127.0.0.1:443.  Roblox connects directly
     (no HTTP CONNECT tunnel needed) and we present a leaf cert signed by
     our local CA.  Roblox's libcurl validates it against the CA we install
     into each Roblox version's ssl/cacert.pem.
  3. On stop, remove our hosts entries and stop the server.

Privilege requirement:
  Windows runs the proxy elevated. On macOS, a small root LaunchDaemon owns
  port 443 and hosts-file writes while this proxy and the GUI stay unprivileged.

VPN compatibility:
  Loopback (127.0.0.1) traffic is never routed through VPN adapters.
  Only our proxy->CDN upstream connections go through the VPN (correct).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import platform
import ssl
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, TypeIs, cast

if TYPE_CHECKING:
    from fleasion.config.manager import ConfigManager
    from fleasion.utils.linux_clients import LinuxClientDescriptor, LinuxClientInstallation

    from .types import (
        AutoReplaceRule as AutoReplaceRule,
        ModuleInterceptor as _ModuleInterceptor,
        ProxyRequestLogEntry as ProxyRequestLogEntry,
    )

from fleasion.cache.cache_manager import CacheManager
from fleasion.utils import (
    MACOS_PROXY_BACKEND_PORT,
    PROXY_PORT,
    delete_cache,
    format_count,
    is_roblox_running,
    launch_as_standard_user,
    log_buffer,
    macos_proxy_helper,
    macos_rosemary_gate,
    run_in_thread,
    terminate_roblox,
    wait_for_roblox_exit,
    wait_for_roblox_window,
)
from fleasion.utils.certs import (
    generate_ca,
    generate_host_cert,
    generate_multi_host_cert,
    get_ca_pem,
)
from fleasion.utils.json_types import JsonObject, JsonValue, is_object_dict
lazy from fleasion.gui import json_viewer
lazy from fleasion.utils import linux_clients, linux_proxy_helper, platform_linux, platform_macos
lazy from libfleasion import keyscan

from .addons import (
    CacheScraper,
    CustomFFlagModifier,
    ProfilePictureSpoofer,
    TextureStripper,
    UsernameSpoofer,
)
from .inspection.preview import rebuild_edited_message
from .roblox_hosts import (
    ASSET_DELIVERY_HOST,
    BASE_INTERCEPT_HOSTS,
    CDN_HOSTS,
    CUSTOM_FFLAGS_INTERCEPT_HOSTS,
    GAMEJOIN_HOST,
    INTERCEPT_HOSTS,
    MODULE_INTERCEPT_HOSTS,
    PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS,
    THUMBNAILS_API_HOST,
    USERNAME_SPOOFER_INTERCEPT_HOSTS,
)
from .server import FleasionProxy
from .startup import proxy_certs, self_tests, upstream_setup
from .system import (
    dns,
    host_os,
    hosts_file,
    hosts_watchdog,
    processes,
    roblox_ca,
    roblox_installs,
    trust_store,
)
from .transport.tls import PROXY_TLS_MAX_VERSION
from .upstream import HttpProxyConfig, UpstreamEndpoint, UpstreamMode
from .windows_proxy import detect_windows_proxy, detected_http_proxy

logger = logging.getLogger(__name__)

type _CancelCheck = Callable[[], bool]

_WINDOWS_PROACTOR_ACCEPT_WINERROR = 10014

# How long Sober's custom FFlag route waits before arming, and how often it polls
SOBER_CUSTOM_FFLAG_ROUTE_ARM_DELAY_SECONDS = 30.0
_SOBER_CUSTOM_FFLAG_POLL_SECONDS = 0.25


class _RetryProxyWithWindowsSelectorError(RuntimeError):
    """Signal the proxy worker to replace a broken Windows Proactor loop."""


_RetryProxyWithWindowsSelector = _RetryProxyWithWindowsSelectorError


class _ProxyCertificateState(TypedDict):
    proxy_ca_dir: Path
    ca_cert_path: Path
    ca_key_path: Path
    host_certs: dict[str, tuple[Path, Path]]
    default_cert: tuple[Path, Path]


class _ProxyStartupState(_ProxyCertificateState):
    ca_pem: str
    selected_linux_client_key: str | None
    ca_patch_ok: bool


class _ProxyServerState(TypedDict):
    active_hosts: set[str]
    use_linux_helper: bool
    env_proxy_intercept_excluded_hosts: set[str]
    listen_port: int


def _socket_local_address(socket_obj: object | None) -> object | None:
    if socket_obj is None:
        return None
    getsockname_value = getattr(socket_obj, 'getsockname', None)
    if not callable(getsockname_value):
        return None
    getsockname = cast('Callable[[], object]', getsockname_value)
    try:
        return getsockname()
    except OSError:
        return None


def _is_auto_replace_rule(value: object) -> TypeIs[AutoReplaceRule]:
    if not is_object_dict(value):
        return False
    enabled = value.get('enabled')
    if enabled is not None and not isinstance(enabled, bool):
        return False
    string_fields = ('direction', 'host_filter', 'path_filter', 'type', 'match', 'replacement')
    return all(field not in value or isinstance(value[field], str) for field in string_fields)


class ProxyMaster:
    """Manages the Fleasion proxy lifecycle."""

    def __init__(
        self,
        config_manager: ConfigManager,
        on_proxy_start_error: Callable[[str, host_os.ErrorDetails], None] | None = None,
    ) -> None:
        self.config_manager = config_manager
        self._on_proxy_start_error = on_proxy_start_error
        if host_os.IS_LINUX and not platform_linux.recover_stale_linux_client_env_proxy_override():
            log_buffer.log(
                'Launcher',
                'Could not recover a stale Linux Env Proxy override during startup; '
                'the persisted ownership marker was kept for a later retry',
            )
        cache_manager_factory = cast('Callable[[ConfigManager], CacheManager]', CacheManager)
        self.cache_manager = cache_manager_factory(config_manager)

        # Singleton addon instances - GUI holds references to these directly
        self.cache_scraper = CacheScraper(self.cache_manager)
        self.cache_scraper.set_enabled(False)

        # Wire scraper into cache_manager for private asset downloads
        self.cache_manager.set_scraper(self.cache_scraper)
        self.username_spoofer = UsernameSpoofer(config_manager)
        self.profile_picture_spoofer = ProfilePictureSpoofer(config_manager)
        self.custom_fflag_modifier = CustomFFlagModifier(
            config_manager, reload_settings_from_disk=True
        )

        self._texture_stripper: TextureStripper | None = None

        self._proxy: FleasionProxy | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._active_proxy_port: int | None = None
        self._env_proxy_loopback_host = '127.0.0.1'
        self._active_local_tls_max_version = PROXY_TLS_MAX_VERSION
        self._tls_startup_attempts: list[host_os.ErrorDetails] = []
        self._lock = threading.Lock()
        self._env_proxy_ready = threading.Event()
        self._hosts_proxy_ready = threading.Event()
        self._windows_proactor_accept_fault = False
        self._windows_selector_fallback_attempted = False
        self._hosts_installed: bool = False
        self._active_env_proxy_mode: bool = False
        # macOS Hosts File routing is global: authorize it only for an owned guest
        self._macos_managed_hosts_armed = False
        self._macos_managed_hosts_generation = 0
        self._macos_managed_hosts_lock = threading.RLock()
        self._active_linux_client_installation = (
            roblox_installs.selected_linux_client_installation() if host_os.IS_LINUX else None
        )
        self._active_linux_client_key: str | None = getattr(
            self._active_linux_client_installation, 'key', None
        )
        self._linux_env_proxy_override_client_key: str | None = None
        # Compatibility alias retained for callers/tests that only knew Sober.
        self._sober_env_proxy_override_active: bool = False
        self._active_intercept_hosts: set[str] = set(BASE_INTERCEPT_HOSTS)
        self._env_proxy_intercept_match: str = ''
        # In-memory only, on purpose - never read from or written to
        # config_manager, so it always resets to False on every app launch.
        self._env_proxy_intercept_all: bool = False
        self._roblox_player_running: bool = False
        self._watchdog_stop: threading.Event | None = None
        self._watchdog_thread: threading.Thread | None = None
        self._sober_fflag_timer_stop: threading.Event | None = None
        self._sober_fflag_timer_thread: threading.Thread | None = None
        self._module_interceptors: list[_ModuleInterceptor] = [
            self.username_spoofer,
            self.profile_picture_spoofer,
        ]
        self._cert_refresh_lock = threading.Lock()
        self._last_cert_refresh_by_exe: dict[Path, tuple[float, str]] = {}

    @property
    def is_running(self) -> bool:
        return self._running

    def verified_sober_session_identity(self) -> tuple[str, str] | None:
        """Return the Sober instance that actually sent decrypted proxy traffic."""
        if (
            not host_os.IS_LINUX
            or getattr(self, '_active_linux_client_key', None) != 'sober'
            or not getattr(self, '_sober_env_proxy_override_active', False)
        ):
            return None
        proxy = getattr(self, '_proxy', None)
        if proxy is None:
            return None
        return proxy.verified_sober_session_identity()

    def hosts_upstream_ip(self, host: str) -> str | None:
        """Public origin address saved before managed hosts entries took effect.

        Fleasion's own authenticated HTTPS requests must not hit its direct TLS
        splice listener, which only has Roblox Player session keys. Never use
        post-redirect OS DNS here: it would resolve to Fleasion's loopback IP.
        """
        normalized = host.strip().lower().rstrip('.')
        with self._lock:
            if not (
                self._running
                and self._hosts_installed
                and normalized in self._active_intercept_hosts
            ):
                return None
            proxy = self._proxy
        if proxy is None:
            return None
        endpoints = proxy.upstreams.endpoints_for_hosts([normalized]).get(normalized, [])
        for endpoint in endpoints:
            if endpoint.ip is None:
                continue
            try:
                address = ipaddress.ip_address(endpoint.ip)
            except ValueError:
                continue
            if address.is_global:
                return str(address)
        return None

    def hosts_intercepts_host(self, host: str) -> bool:
        """Return whether managed hosts routing currently sends *host* through Fleasion."""
        normalized = host.strip().lower().rstrip('.')
        if not normalized:
            return False
        with self._lock:
            return (
                self._running
                and self._hosts_installed
                and normalized in self._active_intercept_hosts
            )

    def _proxy_debug_enabled(self) -> bool:
        return bool(self.config_manager.settings.get('_runtime_proxy_debug', False))

    def _proxy_debug_mode(self) -> str:
        mode = str(
            self.config_manager.settings.get('_runtime_proxy_debug_mode', 'full') or 'full'
        ).lower()
        return mode if mode in {'a', 'b', 'c', 'd', 'e', 'full'} else 'full'

    def _effective_upstream_mode(self) -> str:
        if self._proxy_debug_enabled() and self._proxy_debug_mode() == 'e':
            return UpstreamMode.SYSTEM_PROXY.value
        return self.config_manager.upstream_transport_mode

    def _use_env_proxy_mode(self) -> bool:
        return str(getattr(self.config_manager, 'proxy_mode', 'hosts') or 'hosts') == 'env'

    @staticmethod
    def _has_active_linux_splice_target(splice_env: str) -> bool:
        backend_env = os.environ.get('FLEASION_SPLICE_BACKEND', '').strip().lower()
        if splice_env in {'rosemary', 'cordial', 'nightcap', 'mocktail', 'sober'} or backend_env:
            return True
        if keyscan.find_rosemary_pid() is not None:
            return True
        if keyscan.find_android_community_pid() is not None:
            return True
        return keyscan.find_sober_pid() is not None

    def _use_splice_transport(self) -> bool:  # ruff: ignore[too-many-return-statements]
        splice_env = os.environ.get('FLEASION_SPLICE', '1').strip().lower()
        if splice_env in {'0', 'false', 'no', 'off'}:
            return False
        if host_os.IS_WINDOWS:
            return True
        if host_os.IS_MACOS:
            return macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE and bool(
                getattr(self.config_manager, 'macos_rosemary_enabled', False)
            )
        if host_os.IS_LINUX:
            # Proxy startup normally precedes Player startup. Select the splice
            # backend from the configured client, not only a running process.
            active_client_key = getattr(self, '_active_linux_client_key', None)
            if active_client_key in {'rosemary', 'sober', 'mocktail', 'nightcap', 'cordial'}:
                return True
            if active_client_key is None:
                selected = roblox_installs.selected_linux_client_installation()
                if selected is not None and selected.key in {
                    'rosemary',
                    'sober',
                    'mocktail',
                    'nightcap',
                    'cordial',
                }:
                    return True
            return self._has_active_linux_splice_target(splice_env)
        return False

    def can_live_switch_to_hosts(self) -> bool:
        """Return whether this process has a safe hosts-mode privilege path."""
        if host_os.IS_WINDOWS:
            return host_os.is_admin()
        if host_os.IS_MACOS:
            return macos_proxy_helper.helper_is_ready()
        # Linux hosts mutation and privileged port ownership are delegated to
        # the root helper, so the normal-user GUI never needs to restart.
        return host_os.IS_LINUX

    def roblox_env_proxy_url(self) -> str:
        port = self._active_proxy_port or MACOS_PROXY_BACKEND_PORT
        host = getattr(self, '_env_proxy_loopback_host', '127.0.0.1')
        url_host = f'[{host}]' if ':' in host else host
        return f'http://{url_host}:{port}'

    def _linux_client_installation(self) -> LinuxClientInstallation | None:
        installation = getattr(self, '_active_linux_client_installation', None)
        if installation is not None:
            return installation
        # Raw ``__new__`` test doubles predate selected-client state. Resolve
        # the configured client when possible and otherwise retain Sober's
        # historical behavior.
        return roblox_installs.selected_linux_client_installation()

    def _apply_synthetic_cdn_default(self) -> None:
        """Use durable per-asset CDN routes whenever the CDN hosts are intercepted.

        Roblox stores the CDN location from a batch in its on-disk redirect
        cache and reuses it after server hops and retries. A one-shot route on
        the original URL is gone by then, so the original asset loads and stays
        cached. A durable route must only be issued when its CDN host reaches
        this proxy, which excludes the debug modes that leave CDN traffic alone.
        """
        texture_stripper = self._texture_stripper
        if texture_stripper is None:
            return
        enabled = self._desired_intercept_hosts() >= CDN_HOSTS
        texture_stripper.set_synthetic_cdn_default(enabled)
        if texture_stripper.synthetic_cdn_enabled:
            log_buffer.log('Replacer', 'Durable per-asset replacement routes enabled')

    def _linux_client_key(self) -> str | None:
        if hasattr(self, '_active_linux_client_key'):
            return self._active_linux_client_key
        installation = self._linux_client_installation()
        return getattr(installation, 'key', None) or ('sober' if host_os.IS_LINUX else None)

    def _linux_client_descriptor(self) -> LinuxClientDescriptor | None:
        installation = self._linux_client_installation()
        descriptor = getattr(installation, 'client', None)
        if descriptor is not None:
            return descriptor
        client_key = self._linux_client_key()
        if client_key is None:
            return None
        try:
            return linux_clients.get_linux_client(client_key)
        except ValueError:
            return None

    def _linux_proxy_passthrough_hosts(self) -> set[str]:
        """Return bootstrap hosts that the selected client must tunnel."""
        descriptor = self._linux_client_descriptor()
        return set(getattr(descriptor, 'proxy_passthrough_hosts', ()))

    def _linux_env_proxy_excluded_hosts(self) -> set[str]:
        """Return selected-client hosts that explicit mode must tunnel."""
        hosts = self._linux_proxy_passthrough_hosts()
        descriptor = self._linux_client_descriptor()
        route_delay = getattr(descriptor, 'clientsettings_route_delay_seconds', 0.0)
        if route_delay > 0 and not getattr(self, '_sober_native_keylog_armed', False):
            # The first ClientSettings request is made by Sober's pinned
            # bootstrap client, so keep it tunneled until the descriptor's
            # route-arm delay has elapsed.
            hosts.update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        return hosts

    def _arm_linux_env_proxy_override(self) -> bool:
        """Arm the explicit proxy for exactly the selected Linux client."""
        client_key = self._linux_client_key()
        if client_key is None:
            log_buffer.log('Launcher', 'Cannot arm Linux Env Proxy: no client is selected')
            return False
        native_sober_keylog = (
            client_key == 'sober'
            and self._use_splice_transport()
            and not os.environ.get('FLEASION_SPLICE_KEYLOG')
        )
        if native_sober_keylog:
            armed = platform_linux.set_linux_client_env_proxy_override(
                self.roblox_env_proxy_url(), client_key=client_key, sober_native_keylog=True
            )
        else:
            armed = platform_linux.set_linux_client_env_proxy_override(
                self.roblox_env_proxy_url(), client_key=client_key
            )
        if not armed and native_sober_keylog:
            # Native key logging can be unavailable on older Flatpak runtimes
            # Keep the original safe ClientSettings startup bypass in that case
            log_buffer.log(
                'Launcher',
                'Sober native TLS key logging unavailable; using delayed ClientSettings routing',
            )
            armed = platform_linux.set_linux_client_env_proxy_override(
                self.roblox_env_proxy_url(), client_key=client_key
            )
            native_sober_keylog = False
        if armed:
            self._linux_env_proxy_override_client_key = client_key
            self._sober_env_proxy_override_active = client_key == 'sober'
            self._sober_native_keylog_armed = native_sober_keylog
        return bool(armed)

    def _clear_linux_env_proxy_override(self) -> bool:
        """Clear only the client override armed by this proxy instance."""
        client_key = getattr(self, '_linux_env_proxy_override_client_key', None)
        if client_key is None and getattr(self, '_sober_env_proxy_override_active', False):
            client_key = 'sober'
        if client_key is None:
            return True
        cleared = platform_linux.clear_linux_client_env_proxy_override(client_key=client_key)
        if cleared:
            self._linux_env_proxy_override_client_key = None
            self._sober_env_proxy_override_active = False
            self._sober_native_keylog_armed = False
        return bool(cleared)

    def _arm_linux_hosts_sober_native_keylog(
        self,
        *,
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
            if self._linux_client_key() != 'sober':
                return False
            installation = self._linux_client_installation()
        if (
            not host_os.IS_LINUX
            or installation is None
            or installation.key != 'sober'
            or not self._use_splice_transport()
            or os.environ.get('FLEASION_SPLICE_KEYLOG')
        ):
            return False
        if getattr(self, '_hosts_sober_native_keylog_active', False):
            return True
        if (
            platform_linux.linux_client_main_process(installation) is not None
            and not allow_running_for_replay
        ):
            # Changes to Flatpak overrides affect only future launches. Do not
            # claim immediate decryption of an already-running Sober instance.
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
        self._hosts_sober_native_keylog_active = True
        self._sober_native_keylog_armed = True
        log_buffer.log(
            'CustomFFlags',
            'Sober native TLS key logging armed in Hosts mode; '
            'initial ClientSettings response can be intercepted',
        )
        return True

    def switch_linux_hosts_splice_client(
        self,
        installation: LinuxClientInstallation,
        *,
        replay_sober: bool = False,
    ) -> bool:
        """Switch Auto's Hosts-mode TLS backend without stopping the relay.

        The native Sober keylog may be armed while its original Flatpak runs
        only if the monitor captured a verified, replayable launch generation.
        The monitor is responsible for replaying that generation after success.
        """
        if (
            not host_os.IS_LINUX
            or self._use_env_proxy_mode()
            or not getattr(self, '_running', False)
            or not self.wait_for_hosts_proxy_ready(timeout=0.0)
        ):
            return False
        key = installation.key
        previous = self._linux_client_key()
        if key == previous:
            # Auto may have identified Sober before its launch arguments were
            # observable. Retry arming only for a later verified generation.
            if (
                key == 'sober'
                and replay_sober
                and not getattr(self, '_hosts_sober_native_keylog_active', False)
            ):
                if not self._arm_linux_hosts_sober_native_keylog(
                    installation=installation, allow_running_for_replay=True
                ):
                    return False
                self.refresh_username_spoofer_interception()
            return True
        proxy = getattr(self, '_proxy', None)
        loop = getattr(self, '_loop', None)
        if proxy is None or loop is None or not loop.is_running():
            return False

        armed_new = False
        if key == 'sober' and replay_sober:
            was_armed = bool(getattr(self, '_hosts_sober_native_keylog_active', False))
            armed = self._arm_linux_hosts_sober_native_keylog(
                installation=installation, allow_running_for_replay=True
            )
            armed_new = armed and not was_armed
            if not armed:
                log_buffer.log(
                    'Launcher',
                    'Auto Hosts Sober key logging could not be armed; retaining memory-scanner fallback',
                )

        try:
            future = asyncio.run_coroutine_threadsafe(
                self._switch_hosts_splice_client_on_loop(proxy, key), loop
            )
            switched = future.result(timeout=5.0)
        except (RuntimeError, TimeoutError, OSError) as exc:
            log_buffer.log('Launcher', f'Auto Hosts TLS client switch failed: {type(exc).__name__}')
            switched = False
        if not switched:
            if armed_new:
                self._clear_linux_hosts_sober_native_keylog()
            return False
        self._active_linux_client_installation = installation
        self._active_linux_client_key = key
        # The fallback ClientSettings arm timer is tied to a specific client
        # generation. Rebuild it after an Auto switch (or stop it for Rosemary).
        self._stop_linux_sober_custom_fflag_timer()
        self._start_linux_sober_custom_fflag_timer()
        # Sober's override stays owned until shutdown when switching away:
        # other still-running Sober sessions may depend on its keylog file.
        self.refresh_username_spoofer_interception()
        log_buffer.log(
            'Launcher',
            f'Auto Hosts TLS key provider switched from {previous or "none"} to {key} '
            'without restarting the privileged relay',
        )
        return True

    @staticmethod
    async def _switch_hosts_splice_client_on_loop(proxy: FleasionProxy, key: str) -> bool:
        """Serialize provider replacement with incoming TLS handshakes."""
        return proxy.switch_splice_linux_client(key)

    def arm_linux_hosts_sober_keylog_if_idle(self) -> bool:
        """Prepare Sober's next launch after an unreplayable active session exits."""
        if (
            not host_os.IS_LINUX
            or self._use_env_proxy_mode()
            or self._linux_client_key() != 'sober'
            or not self.wait_for_hosts_proxy_ready(timeout=0.0)
        ):
            return False
        if getattr(self, '_hosts_sober_native_keylog_active', False):
            return True
        if not self._arm_linux_hosts_sober_native_keylog():
            return False
        self.refresh_username_spoofer_interception()
        return True

    def _clear_linux_hosts_sober_native_keylog(self) -> bool:
        if not getattr(self, '_hosts_sober_native_keylog_active', False):
            return True
        if not platform_linux.clear_sober_native_keylog_override():
            return False
        self._hosts_sober_native_keylog_active = False
        self._sober_native_keylog_armed = False
        return True

    def _cleanup_linux_client_proxy_state(self) -> None:
        """Restore selected-client state after any proxy shutdown path."""
        if host_os.IS_LINUX:
            self._clear_linux_env_proxy_override()
            self._clear_linux_hosts_sober_native_keylog()

    def wait_for_env_proxy_ready(
        self, timeout: float = 15.0, *, cancelled: _CancelCheck | None = None
    ) -> bool:
        """Wait for bind/TLS readiness while allowing restart handoff cancellation."""
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            if cancelled is not None and cancelled():
                return False
            if self._env_proxy_ready.wait(min(0.1, max(0.0, deadline - time.monotonic()))):
                return True
            thread = self._thread
            if thread is not None and not thread.is_alive():
                return False
        return self._env_proxy_ready.is_set()

    def wait_for_hosts_proxy_ready(
        self, timeout: float = 30.0, *, cancelled: _CancelCheck | None = None
    ) -> bool:
        """Wait until port 443, TLS, hosts entries, and watchdog are all active."""
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            if cancelled is not None and cancelled():
                return False
            if self._hosts_proxy_ready.wait(min(0.1, max(0.0, deadline - time.monotonic()))):
                return True
            thread = self._thread
            if thread is not None and not thread.is_alive():
                return False
        return self._hosts_proxy_ready.is_set()

    def _roblox_ca_target(self, exe_path: Path) -> tuple[Path, str] | None:
        ca_cert_path = proxy_certs.current_proxy_ca_dir() / 'ca.crt'
        if not ca_cert_path.exists():
            return None
        exe_path = Path(exe_path)
        if roblox_installs.is_macos_studio_bundle_path(exe_path):
            return None
        ca_pem = get_ca_pem(ca_cert_path)
        if host_os.IS_MACOS:
            roblox_dir = platform_macos.resource_root_from_executable(exe_path) or exe_path.parent
        elif host_os.IS_LINUX:
            dirs = platform_linux.find_roblox_resource_dirs(include_studio=False)
            roblox_dir = dirs[0] if dirs else exe_path.parent
        else:
            roblox_dir = exe_path.parent
        return roblox_dir / 'ssl' / 'cacert.pem', ca_pem

    def inspect_env_proxy_roblox_ca(
        self, exe_path: Path, reason: str
    ) -> roblox_ca.CacertInspection:
        target = self._roblox_ca_target(exe_path)
        if target is None:
            return {'healthy': False, 'error': 'Roblox CA target is unavailable'}
        ca_file, ca_pem = target
        return roblox_ca.log_cacert_state(ca_file, ca_pem, reason)

    def ensure_env_proxy_roblox_ca(
        self, exe_path: Path, *, settle: bool = False
    ) -> host_os.ErrorDetails:
        """Settle, directly repair, and fully verify Player's CA bundle."""
        if self._use_splice_transport():
            return {'success': True, 'healthy': True, 'changed': False, 'splice': True}
        if settle:
            time.sleep(roblox_ca.CACERT_LAUNCH_SETTLE_SECONDS)
        before = self.inspect_env_proxy_roblox_ca(
            exe_path, f'Env Proxy cacert.pem before launch preparation for {Path(exe_path).name}'
        )
        if not before.get('healthy'):
            roblox_ca.check_and_patch_running_roblox_ca(Path(exe_path))
        after = self.inspect_env_proxy_roblox_ca(
            exe_path, f'Env Proxy cacert.pem after launch preparation for {Path(exe_path).name}'
        )
        return {
            'success': bool(after.get('healthy')),
            'healthy': bool(after.get('healthy')),
            'changed': before.get('sha256') != after.get('sha256'),
            'path': after.get('path'),
            'error': after.get('error'),
            'state': after,
        }

    def monitor_env_proxy_roblox_ca(
        self,
        exe_path: Path,
        cancel_event: threading.Event,
        *,
        duration: float = roblox_ca.CACERT_LAUNCH_POLL_SECONDS,
    ) -> host_os.ErrorDetails:
        """Require CA health for the complete post-launch observation window."""
        if self._use_splice_transport():
            return {'success': True, 'healthy': True, 'changed': False, 'splice': True}
        deadline = time.monotonic() + max(0.0, duration)
        unhealthy_samples = 0
        last_state: roblox_ca.CacertInspection = {}
        while time.monotonic() < deadline:
            if cancel_event.is_set():
                return {'success': False, 'cancelled': True, 'state': last_state}
            last_state = self.inspect_env_proxy_roblox_ca(
                exe_path, f'Env Proxy post-launch cacert.pem health for {Path(exe_path).name}'
            )
            if last_state.get('healthy'):
                unhealthy_samples = 0
            else:
                unhealthy_samples += 1
                if unhealthy_samples >= 2:
                    return {
                        'success': False,
                        'healthy': False,
                        'path': last_state.get('path'),
                        'error': last_state.get('error') or 'cacert.pem became unhealthy',
                        'state': last_state,
                    }
            cancel_event.wait(roblox_ca.CACERT_LAUNCH_POLL_INTERVAL_SECONDS)
        return {
            'success': bool(last_state.get('healthy')),
            'healthy': bool(last_state.get('healthy')),
            'path': last_state.get('path'),
            'error': last_state.get('error'),
            'state': last_state,
        }

    def get_env_proxy_traffic(self) -> list[ProxyRequestLogEntry]:
        """Every request/tunnel the explicit proxy has logged, intercepted or not."""
        if self._proxy is None:
            return []
        return self._proxy.inspector.entries()

    def clear_env_proxy_traffic(self) -> None:
        if self._proxy is None:
            return
        self._proxy.inspector.clear()

    def format_env_proxy_request_preview(self, entry: ProxyRequestLogEntry) -> str:
        if self._proxy is None:
            return ''
        return self._proxy.inspector.request_preview(entry)

    def format_env_proxy_response_preview(self, entry: ProxyRequestLogEntry) -> str:
        if self._proxy is None:
            return ''
        return self._proxy.inspector.response_preview(entry)

    def get_env_proxy_intercept_match(self) -> str:
        """Return the session's active request/URL auto-intercept filter."""
        return str(getattr(self, '_env_proxy_intercept_match', ''))

    def set_env_proxy_intercept_match(self, text: str) -> None:
        """Interception is armed purely by this being non-empty text - nothing else gates it."""
        previous = self.get_env_proxy_intercept_match()
        self._env_proxy_intercept_match = text
        if self._proxy is not None:
            self._proxy.inspector.set_match(text)
        if bool(previous) != bool(text):
            log_buffer.log(
                'Proxy',
                'Automatic request interception '
                f'{"enabled" if text else "disabled"} (session-only)',
            )

    def get_env_proxy_intercept_all(self) -> bool:
        """Return the current session's Intercept All setting for UI synchronization."""
        return bool(getattr(self, '_env_proxy_intercept_all', False))

    def set_env_proxy_intercept_all(self, enabled: bool) -> None:
        """Toggle whether hosts outside Fleasion's own feature set also get
        decrypted/logged. Deliberately not persisted anywhere - this always
        starts back at False on every launch, regardless of what it was
        last set to.
        """
        old_value = self.get_env_proxy_intercept_all()
        self._env_proxy_intercept_all = bool(enabled)
        if self._proxy is not None:
            self._proxy.set_intercept_all_hosts(enabled)
        if old_value != self._env_proxy_intercept_all:
            log_buffer.log(
                'Proxy',
                f'Intercept all hosts {"enabled" if enabled else "disabled"} (session-only)',
            )

    def get_auto_replace_rules(self) -> list[AutoReplaceRule]:
        """Auto Replace rules, persisted to config (unlike the env-proxy
        toggles above) so they survive a restart without the dialog needing
        to have been opened.
        """
        stored = self.config_manager.settings.get('auto_replace_rules', [])
        if not isinstance(stored, list):
            return []
        return [value for value in cast('list[object]', stored) if _is_auto_replace_rule(value)]

    def set_auto_replace_rules(self, rules: list[AutoReplaceRule]) -> None:
        stored_rules: list[JsonValue] = []
        for rule in rules:
            stored_rule: JsonObject = {}
            for key, value in rule.items():
                if isinstance(value, str | bool):
                    stored_rule[key] = value
            stored_rules.append(stored_rule)
        self.config_manager.settings['auto_replace_rules'] = stored_rules
        self.config_manager.save()
        if self._proxy is not None:
            self._proxy.set_auto_replace_rules(rules)

    def get_env_proxy_pending_intercepts(self) -> list[tuple[int, str]]:
        if self._proxy is None:
            return []
        return self._proxy.inspector.held()

    def get_env_proxy_pending_data(self, entry_id: int, stage: str) -> bytes | None:
        if self._proxy is None:
            return None
        return self._proxy.inspector.held_data(entry_id, stage)

    def submit_env_proxy_pending(
        self, entry_id: int, stage: str, action: str, edited_text: str | None = None
    ) -> bool:
        if self._proxy is None:
            return False
        return self._proxy.inspector.submit(entry_id, stage, action, edited_text)

    def replay_env_proxy_request(self, entry_id: int, edited_text: str | None = None) -> bool:
        """Resend a captured/edited request fresh, overwriting that SAME
        entry's request/response fields in place - not a new row.
        Fire-and-forget from the GUI's side; the row updates once the
        round-trip completes.
        """
        if self._proxy is None or self._loop is None or not self._loop.is_running():
            return False
        entries = {e['id']: e for e in self._proxy.inspector.entries()}
        entry = entries.get(entry_id)
        if entry is None:
            return False
        host = entry.get('host')
        if not host:
            return False
        if edited_text is not None:
            raw = rebuild_edited_message(edited_text)
        else:
            raw = entry.get('request_raw')
        if not raw:
            return False
        asyncio.run_coroutine_threadsafe(
            self._proxy.replay_request(entry_id, bytes(raw), host), self._loop
        )
        return True

    def _effective_wire_preserving_passthrough(self) -> bool:
        if self._proxy_debug_enabled() and self._proxy_debug_mode() == 'd':
            return True
        if host_os.IS_MACOS or host_os.use_linux_privileged_helper():
            # Helper/relay platforms keep their existing passthrough behavior.
            # Do not use this as evidence that Windows should enable it globally.
            return True
        return self.config_manager.wire_preserving_passthrough

    def original_thumbnail_upstreams(self) -> list[UpstreamEndpoint]:
        """Return real thumbnail endpoints for verified, unspoofed GUI previews."""
        with self._lock:
            proxy = self._proxy
        if proxy is not None:
            endpoints = proxy.upstreams.endpoints_for_hosts([THUMBNAILS_API_HOST]).get(
                THUMBNAILS_API_HOST, []
            )
            if endpoints:
                return endpoints
        return dns.resolve_real_endpoints({THUMBNAILS_API_HOST}).get(THUMBNAILS_API_HOST, [])

    def register_module_interceptor(self, module: _ModuleInterceptor) -> None:
        """Register a module whose request()/response() methods are called for gamejoin traffic."""
        with self._lock:
            if module not in self._module_interceptors:
                self._module_interceptors.append(module)
            interceptors = list(self._module_interceptors)
        if self._proxy is not None:
            self._proxy.set_module_interceptors(interceptors)

    def unregister_module_interceptor(self, module: _ModuleInterceptor) -> None:
        """Unregister a gamejoin traffic interceptor when its owning UI is destroyed."""
        with self._lock:
            before = len(self._module_interceptors)
            self._module_interceptors = [
                interceptor
                for interceptor in self._module_interceptors
                if interceptor is not module
            ]
            if len(self._module_interceptors) == before:
                return
            interceptors = list(self._module_interceptors)
        if self._proxy is not None:
            self._proxy.set_module_interceptors(interceptors)

    def _desired_intercept_hosts(self) -> set[str]:
        if self._proxy_debug_enabled():
            mode = self._proxy_debug_mode()
            if mode == 'a':
                hosts = {GAMEJOIN_HOST}
            elif mode == 'b':
                hosts = {GAMEJOIN_HOST, ASSET_DELIVERY_HOST}
            elif mode == 'c':
                hosts = {GAMEJOIN_HOST, ASSET_DELIVERY_HOST, *CDN_HOSTS}
            else:
                hosts = set(BASE_INTERCEPT_HOSTS)
        else:
            hosts = set(BASE_INTERCEPT_HOSTS)
        spoofer = getattr(self, 'username_spoofer', None)
        spoofer_enabled = spoofer is not None and spoofer.is_enabled()
        if spoofer_enabled:
            hosts.update(USERNAME_SPOOFER_INTERCEPT_HOSTS)
        pfp_spoofer = getattr(self, 'profile_picture_spoofer', None)
        if pfp_spoofer is not None and pfp_spoofer.is_enabled():
            hosts.update(PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS)
        custom_modifier = getattr(self, 'custom_fflag_modifier', None)
        if (
            custom_modifier is not None
            and custom_modifier.is_enabled()
            and self._linux_sober_custom_fflag_routes_ready()
        ):
            hosts.update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        return hosts

    def _log_intercept_configuration(self, reason: str, hosts: set[str]) -> None:
        """Log the feature state that selected the currently routed host set.

        The startup TLS self-test covers this same active route set, so the
        log reports the routes that were actually tested and selected.
        """
        custom_modifier = getattr(self, 'custom_fflag_modifier', None)
        custom_fflags_enabled = (
            custom_modifier is not None and custom_modifier.custom_flags_enabled()
        )
        spoofer = getattr(self, 'username_spoofer', None)
        username_spoofer_enabled = spoofer is not None and spoofer.is_enabled()
        log_buffer.log(
            'InterceptConfig',
            f'{reason}: custom_fflags={"enabled" if custom_fflags_enabled else "disabled"}; '
            'clientsettings_intercepted='
            f'{"yes" if bool(set(hosts) & CUSTOM_FFLAGS_INTERCEPT_HOSTS) else "no"}; '
            f'username_spoofer={"enabled" if username_spoofer_enabled else "disabled"}; '
            'profile_api_intercepted='
            f'{"yes" if bool(set(hosts) & USERNAME_SPOOFER_INTERCEPT_HOSTS) else "no"}; '
            'thumbnails_api_intercepted='
            f'{"yes" if bool(set(hosts) & PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS) else "no"}; '
            f'hosts={", ".join(sorted(hosts))}',
        )

    @staticmethod
    def _sober_boottime() -> float:
        clock_id = getattr(time, 'CLOCK_BOOTTIME', None)
        if clock_id is None:
            return time.monotonic()
        return time.clock_gettime(clock_id)

    def _linux_sober_custom_fflag_routes_ready(self) -> bool:
        """Return when selected-client ClientSettings interception is safe."""
        # Tests (and platform-specific callers) can override one platform flag
        # without clearing the host platform flag.  Treat the Linux delay as
        # active only when Linux is the selected platform.
        if not host_os.IS_LINUX or host_os.IS_WINDOWS or host_os.IS_MACOS:
            return True
        installation = self._linux_client_installation()
        descriptor = self._linux_client_descriptor()
        route_delay = float(
            getattr(
                descriptor,
                'clientsettings_route_delay_seconds',
                SOBER_CUSTOM_FFLAG_ROUTE_ARM_DELAY_SECONDS,
            )
        )
        if getattr(self, '_sober_native_keylog_armed', False):
            return True
        if route_delay <= 0:
            return True
        if installation is None:
            return False
        process = platform_linux.linux_client_main_process(installation)
        if process is None:
            return False
        _pid, started_at = process
        return self._sober_boottime() - started_at >= route_delay

    def _set_linux_sober_clientsettings_passthrough(self, enabled: bool) -> None:
        """Keep Sober's pinned ClientSettings bootstrap outside TLS interception."""
        if self._proxy is None:
            return
        excluded_hosts = set(
            cast('set[str]', getattr(self, '_env_proxy_intercept_excluded_hosts', set[str]()))
        )
        if enabled:
            excluded_hosts.update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        else:
            excluded_hosts.difference_update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        self._env_proxy_intercept_excluded_hosts = excluded_hosts
        self._proxy.set_intercept_excluded_hosts(excluded_hosts)

    def _start_linux_sober_custom_fflag_timer(self) -> None:
        """Arm Linux ClientSettings interception after Sober's bootstrap window."""
        installation = self._linux_client_installation()
        descriptor = self._linux_client_descriptor()
        client_name = getattr(installation, 'display_name', 'Linux Roblox client')
        route_delay = float(
            getattr(
                descriptor,
                'clientsettings_route_delay_seconds',
                SOBER_CUSTOM_FFLAG_ROUTE_ARM_DELAY_SECONDS,
            )
        )
        if getattr(self, '_sober_native_keylog_armed', False):
            return
        if (
            not host_os.IS_LINUX
            or installation is None
            or route_delay <= 0
            or (self._sober_fflag_timer_thread and self._sober_fflag_timer_thread.is_alive())
        ):
            return

        stop_event = threading.Event()
        self._sober_fflag_timer_stop = stop_event

        def _poll() -> None:
            previous_process: tuple[int, float] | None = None
            previous_ready: bool | None = None
            while not stop_event.is_set():
                process = platform_linux.linux_client_main_process(installation)
                ready = False
                if process is not None:
                    _pid, started_at = process
                    ready = self._sober_boottime() - started_at >= route_delay

                if process != previous_process:
                    if process is None and previous_process is not None:
                        log_buffer.log(
                            'CustomFFlags',
                            f'{client_name} closed; Linux ClientSettings interception timer reset',
                        )
                    elif process is not None:
                        remaining = max(
                            0.0,
                            route_delay - (self._sober_boottime() - process[1]),
                        )
                        log_buffer.log(
                            'CustomFFlags',
                            f'Detected {client_name} engine; delaying Linux ClientSettings interception '
                            f'for {remaining:.0f} seconds to pass the pinned bootstrap fetch',
                        )
                    previous_process = process

                if ready != previous_ready:
                    if ready:
                        log_buffer.log(
                            'CustomFFlags',
                            'Linux ClientSettings interception armed; compatibility and custom '
                            'FastFlags will '
                            f"arrive on {client_name}'s 120-second dynamic refresh",
                        )
                    self._set_linux_sober_clientsettings_passthrough(not ready)
                    self.refresh_username_spoofer_interception()
                    previous_ready = ready
                stop_event.wait(_SOBER_CUSTOM_FFLAG_POLL_SECONDS)

        self._sober_fflag_timer_thread = threading.Thread(
            target=_poll, daemon=True, name='fleasion-linux-clientsettings-timer'
        )
        self._sober_fflag_timer_thread.start()

    def _stop_linux_sober_custom_fflag_timer(self) -> None:
        if self._sober_fflag_timer_stop is not None:
            self._sober_fflag_timer_stop.set()
        if self._sober_fflag_timer_thread is not None and self._sober_fflag_timer_thread.is_alive():
            self._sober_fflag_timer_thread.join(timeout=2.0)
        self._sober_fflag_timer_stop = None
        self._sober_fflag_timer_thread = None

    def _startup_intercept_hosts(self) -> set[str]:
        hosts = self._desired_intercept_hosts()
        if host_os.IS_LINUX:
            manual_webui_hosts = (
                hosts_file.hosts_file_loopback_hosts(set(MODULE_INTERCEPT_HOSTS)) - hosts
            )
            if manual_webui_hosts:
                hosts.update(manual_webui_hosts)
                log_buffer.log(
                    'Hosts',
                    'Detected existing Linux loopback hosts entries; treating as active intercepts: '
                    f'{", ".join(sorted(manual_webui_hosts))}',
                )
        return hosts

    def set_roblox_player_running(self, running: bool) -> None:
        with self._lock:
            if self._roblox_player_running == running:
                return
            self._roblox_player_running = running
        self.refresh_username_spoofer_interception()

    def _refresh_env_proxy_interception_locked(
        self,
        desired_hosts: set[str],
        env_proxy: FleasionProxy,
    ) -> None:
        previous_hosts = set(self._active_intercept_hosts)
        added_hosts = desired_hosts - previous_hosts
        retained_hosts = previous_hosts & desired_hosts
        real_endpoints = env_proxy.upstreams.endpoints_for_hosts(
            cast('Sequence[str]', retained_hosts)
        )
        added_endpoints = dns.resolve_real_endpoints(added_hosts) if added_hosts else {}
        real_endpoints.update(added_endpoints)
        upstream_setup.set_proxy_upstream_endpoints(env_proxy, real_endpoints)
        env_proxy.set_intercept_hosts(desired_hosts)
        scraper_ips = upstream_setup.endpoint_ip_candidates(real_endpoints)
        if scraper_ips:
            upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)
        self._active_intercept_hosts = set(desired_hosts)
        log_buffer.log(
            'InterceptConfig',
            f'Env proxy intercepts updated: {", ".join(sorted(desired_hosts))}',
        )

    def _refresh_hosts_interception_locked(
        self,
        desired_hosts: set[str],
        proxy: FleasionProxy,
    ) -> None:
        previous_hosts = set(self._active_intercept_hosts)
        retained_hosts = previous_hosts & desired_hosts
        added_hosts = desired_hosts - previous_hosts
        removed_hosts = previous_hosts - desired_hosts
        log_buffer.log(
            'InterceptConfig',
            'Reconciling routes: '
            f'added={", ".join(sorted(added_hosts)) or "none"}; '
            f'removed={", ".join(sorted(removed_hosts)) or "none"}; '
            f'retained={", ".join(sorted(retained_hosts)) or "none"}',
        )

        # Resolve only routes that are about to be added, and do so before
        # the hosts update. Re-resolving retained hosts here is unsafe because
        # they already point at the loopback proxy.
        real_endpoints = proxy.upstreams.endpoints_for_hosts(cast('Sequence[str]', retained_hosts))
        missing_retained_hosts = retained_hosts - set(real_endpoints)
        if missing_retained_hosts:
            log_buffer.log(
                'Hosts',
                'Keeping existing intercept routes unchanged because their upstream '
                f'endpoints are unavailable: {", ".join(sorted(missing_retained_hosts))}',
            )
        added_endpoints = dns.resolve_real_endpoints(added_hosts) if added_hosts else {}
        real_endpoints.update(added_endpoints)
        upstream_setup.log_upstream_ip_coverage(desired_hosts, real_endpoints)

        if host_os.use_linux_privileged_helper():
            if not linux_proxy_helper.update_helper_hosts(desired_hosts):
                log_buffer.log(
                    'Hosts',
                    'Failed to request Linux helper username spoofer hosts update',
                )
                return
            # The helper changes /etc/hosts, but the direct splice listener
            # separately rejects SNI names outside its interception allowlist.
            # Install upstream routes before accepting the newly redirected hosts.
            upstream_setup.set_proxy_upstream_endpoints(proxy, real_endpoints)
            proxy.set_intercept_hosts(desired_hosts)
            self._active_intercept_hosts = set(desired_hosts)
            scraper_ips = upstream_setup.endpoint_ip_candidates(real_endpoints)
            if scraper_ips:
                upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)
            log_buffer.log(
                'Hosts',
                f'Requested Linux helper intercept update: {", ".join(sorted(desired_hosts))}',
            )
            return

        if host_os.IS_MACOS and not host_os.is_admin():
            hosts_updated = hosts_file.add_hosts_entries(desired_hosts)
        else:
            hosts_updated = (
                not removed_hosts or hosts_file.remove_hosts_entries(removed_hosts)
            ) and (not added_hosts or hosts_file.add_hosts_entries(added_hosts))
        if not hosts_updated:
            log_buffer.log('Hosts', 'Failed to update username spoofer hosts entries')
            return
        dns.flush_dns()
        if not hosts_file.verify_hosts_entries(desired_hosts):
            log_buffer.log('Hosts', 'Failed to verify username spoofer hosts entries')
            return

        upstream_setup.set_proxy_upstream_endpoints(proxy, real_endpoints)
        proxy.set_intercept_hosts(desired_hosts)
        self._active_intercept_hosts = set(desired_hosts)
        scraper_ips = upstream_setup.endpoint_ip_candidates(real_endpoints)
        if scraper_ips:
            upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)
        log_buffer.log(
            'Hosts',
            f'Active intercepts updated: {", ".join(sorted(desired_hosts))}',
        )

    def refresh_username_spoofer_interception(self) -> None:
        """Refresh hosts entries for optional proxy-backed features."""
        desired_hosts = self._desired_intercept_hosts()
        self._log_intercept_configuration('Refresh requested', desired_hosts)

        with self._lock:
            if desired_hosts == self._active_intercept_hosts:
                return
            env_proxy = self._proxy
            if getattr(self, '_active_env_proxy_mode', False) and env_proxy is not None:
                self._refresh_env_proxy_interception_locked(desired_hosts, env_proxy)
                return
            if not self._hosts_installed or self._proxy is None:
                self._active_intercept_hosts = set(desired_hosts)
                return

        if host_os.IS_LINUX and (desired_hosts & MODULE_INTERCEPT_HOSTS):
            ca_cert_path = proxy_certs.current_proxy_ca_dir() / 'ca.crt'
            if not trust_store.ensure_linux_system_trust_for_hosts(desired_hosts, ca_cert_path):
                log_buffer.log(
                    'Hosts',
                    'Skipped Linux WebView-visible intercept update because system trust is not ready',
                )
                return

        with self._lock:
            if desired_hosts == self._active_intercept_hosts:
                return
            proxy = self._proxy
            # Another thread can stop the proxy while system trust is updated
            if not self._hosts_installed or proxy is None:  # pyright: ignore[reportUnnecessaryComparison]
                self._active_intercept_hosts = set(desired_hosts)
                return

            self._refresh_hosts_interception_locked(desired_hosts, proxy)

    def refresh_custom_fflag_interception(self) -> None:
        """Apply the current custom FastFlag proxy toggle immediately."""
        self.prime_custom_fflag_cache()
        self.refresh_username_spoofer_interception()

    def prepare_custom_fflags_for_player_launch(self) -> None:
        """Arm one fresh custom-FFlag response for the next Player launch."""
        custom_modifier = getattr(self, 'custom_fflag_modifier', None)
        if custom_modifier is None:
            return
        enabled = custom_modifier.is_enabled()
        if enabled:
            custom_modifier.prepare_for_player_launch()
        seed_startup_flags = getattr(custom_modifier, 'prime_startup_flag_cache', None)
        if not callable(seed_startup_flags):
            seed_startup_flags = getattr(custom_modifier, 'prime_windows_flag_cache', None)
        if callable(seed_startup_flags):
            seed_startup_flags()
        if enabled:
            log_buffer.log(
                'CustomFFlags',
                'Armed a fresh ClientSettings response for Roblox Player launch',
            )

    def rearm_custom_fflag_delivery_for_player_launch(self) -> None:
        """Re-arm network delivery after the outgoing Player is fully stopped."""
        custom_modifier = getattr(self, 'custom_fflag_modifier', None)
        if custom_modifier is not None and custom_modifier.is_enabled():
            custom_modifier.prepare_for_player_launch()

    def prime_custom_fflag_cache(self, *, allow_running: bool = False) -> bool:
        """Preload startup-only custom FastFlags for the next Player launch."""
        custom_modifier = getattr(self, 'custom_fflag_modifier', None)
        if custom_modifier is None or (is_roblox_running() and not allow_running):
            return False
        seed_startup_flags = getattr(custom_modifier, 'prime_startup_flag_cache', None)
        if not callable(seed_startup_flags):
            seed_startup_flags = getattr(custom_modifier, 'prime_windows_flag_cache', None)
        if not callable(seed_startup_flags):
            return False
        return bool(seed_startup_flags())

    def _emit_proxy_start_error(self, code: str, details: host_os.ErrorDetails) -> None:
        """Forward startup failures to the app layer for user-facing dialogs."""
        if self._on_proxy_start_error is None:
            return
        try:
            self._on_proxy_start_error(code, details)
        except Exception as exc:  # ruff: ignore[blind-except]
            log_buffer.log('Error', f'Failed to dispatch proxy startup error callback: {exc}')

    def _start_watchdog(self) -> None:
        """Start the platform crash guard/heartbeat thread."""
        self._watchdog_stop = threading.Event()
        stop_event = self._watchdog_stop

        def _loop() -> None:
            while not stop_event.wait(hosts_watchdog.WATCHDOG_INTERVAL):
                if host_os.IS_MACOS:
                    if not macos_proxy_helper.helper_heartbeat():
                        log_buffer.log('ProxyHelper', 'macOS proxy helper heartbeat failed')
                else:
                    hosts_watchdog.upsert_watchdog_task()

        self._watchdog_thread = threading.Thread(
            target=_loop, daemon=True, name='fleasion-watchdog'
        )
        self._watchdog_thread.start()

    def _stop_watchdog(self) -> None:
        """Signal the watchdog thread to stop and delete the scheduled task."""
        if self._watchdog_stop:
            self._watchdog_stop.set()
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            self._watchdog_thread.join(timeout=2.0)
        hosts_watchdog.delete_watchdog_task()

    def _refresh_proxy_ips_for_cert_repair(self) -> None:
        if not self._hosts_installed:
            return
        active_hosts = self._startup_intercept_hosts()
        if host_os.use_linux_privileged_helper():
            log_buffer.log(
                'Hosts',
                'Skipping in-place hosts refresh during Linux helper mode; helper owns /etc/hosts and port 443',
            )
            new_endpoints = dns.resolve_real_endpoints(active_hosts)
            if self._proxy is not None and new_endpoints:
                upstream_setup.set_proxy_upstream_endpoints(self._proxy, new_endpoints)
            scraper_ips = upstream_setup.endpoint_ip_candidates(new_endpoints)
            if scraper_ips:
                upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)
            return
        # Remove entries temporarily so getaddrinfo() sees real IPs again.
        hosts_file.remove_hosts_entries(set(INTERCEPT_HOSTS))
        dns.flush_dns()
        new_endpoints = dns.resolve_real_endpoints(active_hosts)
        upstream_setup.log_upstream_ip_coverage(active_hosts, new_endpoints)
        # Re-install entries pointing back to our proxy.
        # Acquire the lock before re-adding to guard against a race with stop():
        # if stop() ran while we were resolving IPs it will have set
        # _hosts_installed = False under this same lock, cancelled all cleanup
        # guards, and returned. Adding entries at that point would leave the
        # hosts file dirty with no mechanism to clean it up.
        with self._lock:
            if not self._hosts_installed:
                return
            if not hosts_file.add_hosts_entries(active_hosts):
                log_buffer.log('Hosts', 'Failed to re-add hosts entries during Roblox cert refresh')
                return
            self._active_intercept_hosts = set(active_hosts)

        dns.flush_dns()
        if not hosts_file.verify_hosts_entries(active_hosts):
            log_buffer.log('Hosts', 'Failed to verify hosts entries during Roblox cert refresh')
            return
        # Update running proxy and scraper with fresh upstream IPs.
        if self._proxy is not None and new_endpoints:
            upstream_setup.set_proxy_upstream_endpoints(self._proxy, new_endpoints)
        scraper_ips = upstream_setup.endpoint_ip_candidates(new_endpoints)
        if scraper_ips:
            upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)

    def _repair_cert_refresh_ips_and_restart_roblox(
        self, exe_path: Path, ca_pem: str, ca_file: Path, reason: str
    ) -> None:
        log_buffer.log('Certificate', f'{reason} — refreshing hosts and restarting...')

        def _patch_cert() -> None:
            roblox_ca.check_and_patch_running_roblox_ca(exe_path)

        def _refresh_ips() -> None:
            self._refresh_proxy_ips_for_cert_repair()

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix='fleasion-cert-refresh') as pool:
            f_cert = pool.submit(_patch_cert)
            f_ips = pool.submit(_refresh_ips)
        # Both futures are done after the with block (shutdown waits for them).

        for label, fut in (('cert patch', f_cert), ('IP refresh', f_ips)):
            if fut.exception():
                log_buffer.log('Certificate', f'Error during {label}: {fut.exception()}')

        roblox_ca.log_cacert_state(
            ca_file,
            ca_pem,
            f'cacert.pem before Roblox restart for {exe_path.parent.name}',
        )
        log_buffer.log(
            'Certificate',
            'Cert injected and IPs refreshed — waiting for Roblox to finish launching...',
        )
        if not wait_for_roblox_window(timeout=60.0):
            log_buffer.log(
                'Certificate',
                'Warning: Roblox window did not appear within 60 s — restarting anyway',
            )
        time.sleep(2)

        log_buffer.log('Certificate', 'Restarting Roblox...')
        terminate_roblox()
        if not wait_for_roblox_exit(timeout=15.0):
            log_buffer.log(
                'Certificate',
                'Warning: Roblox did not exit within 15 s — skipping restart',
            )
            return

        try:
            if not launch_as_standard_user(exe_path):
                msg = 'launch failed'
                raise OSError(msg)
            log_buffer.log('Certificate', f'Roblox restarted: {exe_path.name}')
        except OSError as exc:
            log_buffer.log('Certificate', f'Failed to restart Roblox: {exc}')

    def refresh_and_restart_roblox(self, exe_path: Path) -> None:
        """Validate launch-time Roblox CA state, repair it, and restart once if needed.

        Roblox/Fishstrap can rewrite ssl/cacert.pem after the first process is
        observed. A single immediate "already patched" check is therefore not
        enough. This method records the initial state, waits briefly for launch
        file churn to settle, then polls the active bundle. If the bundle is
        overwritten or incomplete, it patches certs, refreshes hosts/upstream IPs,
        and restarts Roblox exactly once for that launch window.
        """
        if self._use_splice_transport():
            return
        ca_cert_path = proxy_certs.current_proxy_ca_dir() / 'ca.crt'
        if not ca_cert_path.exists():
            return

        exe_path = Path(exe_path)
        if roblox_installs.is_macos_studio_bundle_path(exe_path):
            log_buffer.log(
                'Certificate',
                f'Skipping macOS Roblox Studio CA refresh for {exe_path.name}',
            )
            return
        ca_pem = get_ca_pem(ca_cert_path)
        if host_os.IS_MACOS:
            roblox_dir = platform_macos.resource_root_from_executable(exe_path) or exe_path.parent
        elif host_os.IS_LINUX:
            dirs = platform_linux.find_roblox_resource_dirs(include_studio=False)
            roblox_dir = dirs[0] if dirs else exe_path.parent
        else:
            roblox_dir = exe_path.parent
        ca_file = roblox_dir / 'ssl' / 'cacert.pem'

        if not self._cert_refresh_lock.acquire(blocking=False):
            log_buffer.log(
                'Certificate',
                f'Roblox launch CA refresh already in progress for {exe_path.parent.name}; skipping duplicate trigger',
            )
            return

        try:
            initial_state = roblox_ca.log_cacert_state(
                ca_file,
                ca_pem,
                f'Roblox launch initial cacert.pem state for {exe_path.parent.name}',
            )
            now = time.monotonic()
            last_refresh = self._last_cert_refresh_by_exe.get(exe_path)
            initial_sha = str(initial_state.get('sha256') or '')
            if last_refresh is not None:
                last_time, last_sha = last_refresh
                if (
                    now - last_time < roblox_ca.CACERT_RESTART_DEDUP_SECONDS
                    and initial_sha == last_sha
                ):
                    log_buffer.log(
                        'Certificate',
                        f'Roblox launch CA repair recently ran for {exe_path.parent.name}; '
                        'skipping duplicate restart because cacert.pem hash is unchanged',
                    )
                    return

            time.sleep(roblox_ca.CACERT_LAUNCH_SETTLE_SECONDS)
            stable_state = roblox_ca.log_cacert_state(
                ca_file,
                ca_pem,
                f'Roblox launch settled cacert.pem state for {exe_path.parent.name}',
            )
            if stable_state.get('sha256') != initial_state.get('sha256'):
                log_buffer.log(
                    'Certificate',
                    f'cacert.pem changed during Roblox launch for {exe_path.parent.name}: '
                    f'{str(initial_state.get("sha256") or "none")[:12]} -> '
                    f'{str(stable_state.get("sha256") or "none")[:12]}',
                )

            deadline = time.monotonic() + roblox_ca.CACERT_LAUNCH_POLL_SECONDS
            last_state = stable_state
            last_sha = str(stable_state.get('sha256') or '')
            stable_unhealthy_samples = 0
            while time.monotonic() < deadline:
                if bool(last_state.get('healthy')):
                    log_buffer.log(
                        'Certificate',
                        f'Roblox launch detected: stable patched cert confirmed for {exe_path.parent.name}',
                    )
                    return

                time.sleep(roblox_ca.CACERT_LAUNCH_POLL_INTERVAL_SECONDS)
                next_state = roblox_ca.log_cacert_state(
                    ca_file,
                    ca_pem,
                    f'Roblox launch polling cacert.pem state for {exe_path.parent.name}',
                )
                next_sha = str(next_state.get('sha256') or '')
                if next_sha and next_sha != last_sha:
                    log_buffer.log(
                        'Certificate',
                        f'cacert.pem overwritten after Roblox launch for {exe_path.parent.name}: '
                        f'{last_sha[:12] if last_sha else "none"} -> {next_sha[:12]}',
                    )
                    stable_unhealthy_samples = 0
                else:
                    stable_unhealthy_samples += 1
                    if stable_unhealthy_samples >= 2:
                        break
                last_state = next_state
                last_sha = next_sha

            self._last_cert_refresh_by_exe[exe_path] = (time.monotonic(), last_sha)
            self._repair_cert_refresh_ips_and_restart_roblox(
                exe_path,
                ca_pem,
                ca_file,
                'Roblox missing or unstable CA cert',
            )
        finally:
            self._cert_refresh_lock.release()

    @staticmethod
    def _is_windows_proactor_accept_fault(
        loop: asyncio.AbstractEventLoop, context: dict[str, object]
    ) -> bool:
        exc = context.get('exception')
        return bool(
            host_os.IS_WINDOWS
            and 'proactor' in type(loop).__name__.lower()
            and context.get('message') == 'Accept failed on a socket'
            and isinstance(exc, OSError)
            and getattr(exc, 'winerror', None) == _WINDOWS_PROACTOR_ACCEPT_WINERROR
        )

    def _install_proxy_loop_diagnostics(
        self,
        loop: asyncio.AbstractEventLoop,
        env_proxy_mode: bool,
    ) -> None:
        """Capture accept failures swallowed by asyncio's Proactor server loop."""
        self._windows_proactor_accept_fault = False
        loop_name = type(loop).__name__
        mode = 'env' if env_proxy_mode else 'hosts'
        splice = self._use_splice_transport()
        tls_mode = (
            'transport=live_tls_splice; local_tls_max=not_applicable'
            if splice
            else f'transport=legacy_ca_mitm; local_tls_max={PROXY_TLS_MAX_VERSION.name}'
        )
        runtime = (
            f'Python {platform.python_version()} ({platform.python_implementation()}); '
            f'OpenSSL={ssl.OPENSSL_VERSION}; {tls_mode}; '
            f'OS={platform.platform()}; machine={platform.machine() or "unknown"}'
        )
        log_buffer.log(
            'ProxyDiag',
            f'Proxy event loop: {loop_name}; mode={mode}; '
            f'selector_fallback={"yes" if getattr(self, "_windows_selector_fallback_attempted", False) else "no"}; '
            f'{runtime}',
        )

        previous_handler = loop.get_exception_handler()

        def _handle_loop_exception(
            active_loop: asyncio.AbstractEventLoop, context: dict[str, object]
        ) -> None:
            if self._is_windows_proactor_accept_fault(active_loop, context):
                exc = context['exception']
                socket_obj = context.get('socket')
                local_address = _socket_local_address(socket_obj)
                if not self._windows_proactor_accept_fault:
                    self._windows_proactor_accept_fault = True
                    log_buffer.log(
                        'ProxyDiag',
                        'Windows Proactor accept failed after bind: '
                        f'winerror={getattr(exc, "winerror", None)}; '
                        f'errno={getattr(exc, "errno", None)}; '
                        f'loop={type(active_loop).__name__}; mode={mode}; '
                        f'local_address={local_address}; {runtime}; exception={exc!r}. '
                        'The listener may be closed by asyncio; '
                        'a scoped SelectorEventLoop retry will be attempted.',
                    )

            if previous_handler is not None:
                previous_handler(active_loop, context)
            else:
                active_loop.default_exception_handler(context)

        loop.set_exception_handler(_handle_loop_exception)

    def _run_proxy_with_windows_selector_fallback(self) -> None:
        try:
            asyncio.run(self._run_proxy())
        except _RetryProxyWithWindowsSelectorError:
            self._windows_selector_fallback_attempted = True
            reason = (
                f'Proactor accept WinError {_WINDOWS_PROACTOR_ACCEPT_WINERROR}'
                if getattr(self, '_windows_proactor_accept_fault', False)
                else 'Proactor TLS listener failure with healthy blocking TLS'
            )
            log_buffer.log(
                'Proxy',
                'Retrying proxy startup with Windows SelectorEventLoop after ' + reason,
            )
            asyncio.run(self._run_proxy(), loop_factory=asyncio.SelectorEventLoop)

    def _run_proxy_worker(self) -> None:
        self._windows_selector_fallback_attempted = False
        try:
            self._run_proxy_with_windows_selector_fallback()
        except Exception as exc:  # ruff: ignore[blind-except]
            log_buffer.log('Error', f'Proxy failed: {exc}')
            self._running = False
        finally:
            # Flatpak overrides outlive this process.  Always disarm the exact
            # client captured by this worker, including when serve_forever()
            # returns unexpectedly or startup aborts after flags were primed.
            self._cleanup_linux_client_proxy_state()

    async def _run_startup_tls_self_test(
        self,
        hosts: set[str],
        ca_cert_path: Path,
        port: int,
        *,
        explicit_proxy: bool,
    ) -> bool:
        """Validate local TLS and try narrow Windows-only recovery profiles.

        The default remains IPv4 + TLS 1.2.  On Windows, a failed local
        handshake may be caused by the temporary TLS 1.2 compatibility cap
        or by an IPv4-only loopback filter.  Probe one representative host
        before the full route set so those fallbacks do not multiply startup
        time for a machine whose loopback TLS path is broken.
        """
        hosts = set(hosts)
        if not hosts:
            self._tls_startup_attempts = []
            return True

        if getattr(self._proxy, '_tls_splice', False):
            ok, failures = await self_tests.splice_connect_probe_result(
                hosts, port, explicit_proxy=explicit_proxy
            )
            self._tls_startup_attempts = [
                {
                    'loopback': '127.0.0.1',
                    'mode': 'splice_connect',
                    'ok': ok,
                    'failures': list(failures),
                }
            ]
            if ok:
                log_buffer.log(
                    'TLS',
                    'Startup TLS splice transport probe passed for '
                    f'{format_count(hosts, "intercept host")} '
                    '('
                    + ('CONNECT' if explicit_proxy else 'direct TLS')
                    + '/upstream only; live client traffic is required to test decryption)',
                )
            else:
                self_tests.log_tls_self_test_failures(failures)
            return ok

        if not host_os.IS_WINDOWS:
            ok = await self_tests.run_tls_self_test(
                hosts, ca_cert_path, port, explicit_proxy=explicit_proxy
            )
            self._tls_startup_attempts = [
                {
                    'loopback': '127.0.0.1',
                    'tls_max': PROXY_TLS_MAX_VERSION.name,
                    'ok': ok,
                    'failures': [],
                }
            ]
            return ok

        proxy = self._proxy
        if proxy is None:
            self._tls_startup_attempts = []
            return False

        profiles: list[tuple[str, ssl.TLSVersion]] = [
            ('127.0.0.1', PROXY_TLS_MAX_VERSION),
            ('127.0.0.1', ssl.TLSVersion.MAXIMUM_SUPPORTED),
        ]
        available_loopbacks = set(proxy.loopback_ips_for_hosts())
        if explicit_proxy and '::1' in available_loopbacks:
            profiles.extend(
                [
                    ('::1', PROXY_TLS_MAX_VERSION),
                    ('::1', ssl.TLSVersion.MAXIMUM_SUPPORTED),
                ]
            )

        representative_hosts = {min(hosts)}
        attempts: list[host_os.ErrorDetails] = []
        current_tls_max = PROXY_TLS_MAX_VERSION

        for index, (loopback_host, tls_max_version) in enumerate(profiles):
            if tls_max_version != current_tls_max:
                proxy.set_local_tls_max_version(tls_max_version)
                current_tls_max = tls_max_version

            probe_hosts = representative_hosts if len(profiles) > 1 else hosts
            ok, failures = await self_tests.tls_self_test_result(
                probe_hosts,
                ca_cert_path,
                port,
                explicit_proxy,
                loopback_host,
                tls_max_version,
            )
            if ok and probe_hosts != hosts:
                ok, failures = await self_tests.tls_self_test_result(
                    hosts,
                    ca_cert_path,
                    port,
                    explicit_proxy,
                    loopback_host,
                    tls_max_version,
                )

            attempts.append(
                {
                    'loopback': loopback_host,
                    'tls_max': tls_max_version.name,
                    'ok': ok,
                    'failures': list(failures),
                }
            )
            if ok:
                self._active_local_tls_max_version = tls_max_version
                if explicit_proxy:
                    self._env_proxy_loopback_host = loopback_host
                self_tests.log_tls_self_test_passed(hosts, explicit_proxy)
                if index:
                    url_host = f'[{loopback_host}]' if ':' in loopback_host else loopback_host
                    log_buffer.log(
                        'ProxyDiag',
                        'Local TLS fallback selected: '
                        f'loopback={url_host}; tls_max={tls_max_version.name}; '
                        f'proxy_url=http://{url_host}:{port}',
                    )
                self._tls_startup_attempts = attempts
                return True

            self_tests.log_tls_self_test_failures(failures)
            if index + 1 < len(profiles):
                next_host, next_max = profiles[index + 1]
                next_url_host = f'[{next_host}]' if ':' in next_host else next_host
                log_buffer.log(
                    'ProxyDiag',
                    'Local TLS route failed; trying fallback '
                    f'loopback={next_url_host}; tls_max={next_max.name}',
                )

        self._tls_startup_attempts = attempts
        return False

    async def _raise_selector_retry_for_proactor_tls_failure(
        self, *, raw_tls_probe_ok: bool = False
    ) -> None:
        loop = getattr(self, '_loop', None)
        accept_fault = bool(getattr(self, '_windows_proactor_accept_fault', False))
        if not host_os.IS_WINDOWS or loop is None:
            return
        is_proactor = 'proactor' in type(loop).__name__.lower()
        has_retry_signal = accept_fault or raw_tls_probe_ok
        fallback_attempted = bool(getattr(self, '_windows_selector_fallback_attempted', False))
        if not is_proactor or not has_retry_signal or fallback_attempted:
            return
        reason = (
            f'Windows Proactor accept WinError {_WINDOWS_PROACTOR_ACCEPT_WINERROR}'
            if accept_fault
            else 'asyncio TLS failed while the blocking raw TLS probe passed'
        )
        log_buffer.log(
            'ProxyDiag',
            f'TLS startup self-test failed after {reason}; cleaning up the failed '
            'listener before Selector retry',
        )
        try:
            proxy = cast('FleasionProxy', self._proxy)
            await proxy.stop()
        except Exception as exc:  # ruff: ignore[blind-except]
            log_buffer.log('ProxyDiag', f'Failed listener cleanup reported: {exc}')
        self._proxy = None
        self._active_proxy_port = None
        self._env_proxy_ready.clear()
        hosts_file.set_active_hosts_loopbacks(None)
        self._running = False
        raise _RetryProxyWithWindowsSelectorError

    def start_for_macos_managed_rosemary(self) -> int:
        """Enable global Hosts redirects for the lifetime of one managed guest."""
        if not host_os.IS_MACOS or self._use_env_proxy_mode():
            msg = 'Managed Rosemary Hosts routing is not selected on macOS'
            raise RuntimeError(msg)
        with self._macos_managed_hosts_lock:
            self._macos_managed_hosts_generation += 1
            self._macos_managed_hosts_armed = True
            self.start()
            return self._macos_managed_hosts_generation

    def release_macos_managed_rosemary_hosts(self, generation: int) -> None:
        """Remove global redirects only for the guest that owns them."""
        with self._macos_managed_hosts_lock:
            if (
                generation != self._macos_managed_hosts_generation
                or not self._macos_managed_hosts_armed
            ):
                return
            self._macos_managed_hosts_armed = False
            if not self._use_env_proxy_mode():
                self.stop()

    def start(self) -> None:
        if host_os.IS_MACOS and not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            log_buffer.log('Proxy', 'Native macOS proxy support is disabled; skipping startup')
            return
        if host_os.IS_MACOS and not bool(
            getattr(getattr(self, 'config_manager', None), 'macos_rosemary_enabled', False)
        ):
            log_buffer.log('Proxy', 'macOS proxy requires an opted-in managed Rosemary launch')
            return
        if (
            host_os.IS_MACOS
            and not self._use_env_proxy_mode()
            and not getattr(self, '_macos_managed_hosts_armed', False)
        ):
            log_buffer.log('Proxy', 'macOS Hosts File routing deferred until managed Roblox launch')
            return
        with self._lock:
            if self._running:
                return
            self._env_proxy_ready.clear()
            self._hosts_proxy_ready.clear()
            self._active_proxy_port = None
            self._env_proxy_loopback_host = '127.0.0.1'
            self._active_local_tls_max_version = PROXY_TLS_MAX_VERSION
            self._tls_startup_attempts = []

            self._thread = threading.Thread(
                target=self._run_proxy_worker,
                daemon=True,
                name='fleasion-proxy',
            )
            self._thread.start()

    def restart_for_mode_switch(self) -> None:
        """Live-swap the running proxy to a new mode without restarting the
        app. The mode change (self.config_manager.proxy_mode) must already
        be persisted by the caller before this runs; stop() cleans up
        whatever the old mode had in place (hosts entries, port bindings),
        then start() picks the new mode back up from config. Only safe to
        call when the new mode needs nothing this process doesn't already
        have - callers should restart the whole app instead when the new
        mode might require elevation this process doesn't hold.
        """

        # Publish the transition before starting the worker. Consumers such
        # as Windows GDK arming must not observe the old proxy as ready and
        # capture its stale port while this restart thread is still pending.
        self._env_proxy_ready.clear()

        def _do_restart() -> None:
            self.stop()
            self.start()

        threading.Thread(target=_do_restart, daemon=True, name='fleasion-proxy-mode-switch').start()

    def stop(self) -> None:
        if host_os.IS_MACOS:
            self._macos_managed_hosts_armed = False
        ready_event = getattr(self, '_env_proxy_ready', None)
        if ready_event is not None:
            ready_event.clear()
        hosts_ready_event = getattr(self, '_hosts_proxy_ready', None)
        if hosts_ready_event is not None:
            hosts_ready_event.clear()
        if self._texture_stripper is not None:
            self._texture_stripper.reset_routes('proxy stop')
        # Profile pictures are application-scoped, not bound to a proxy listener
        # Preserve selected-account identity and already-advertised CDN routes
        # across mode switches; final application teardown calls shutdown()
        self._stop_linux_sober_custom_fflag_timer()
        self._cleanup_linux_client_proxy_state()
        with self._lock:
            if not self._running and not (self._thread and self._thread.is_alive()):
                return
            log_buffer.log('Proxy', 'Stopping proxy...')
            self._active_env_proxy_mode = False

            # Clean up hosts file first so Roblox stops routing to us immediately
            if self._hosts_installed:
                self._stop_watchdog()  # Cancel the force-kill guard task first
                if host_os.use_linux_privileged_helper():
                    hosts_cleaned = linux_proxy_helper.stop_helper()
                else:
                    cleanup_details: host_os.ErrorDetails = {}
                    hosts_cleaned = hosts_file.remove_hosts_entries(
                        set(INTERCEPT_HOSTS), error_details=cleanup_details
                    )
                    if not hosts_cleaned:
                        log_buffer.log(
                            'Error',
                            'Proxy shutdown could not remove Fleasion hosts entries; '
                            f'they may still redirect traffic: {cleanup_details.get("error") or "unknown cleanup failure"}',
                        )
                    dns.flush_dns()  # Clear stale 127.0.0.1 cache so new connections stop coming in
                self._hosts_installed = False
                # Only cancel the reboot guard if the hosts file was actually cleaned.
                # If cleanup failed, the PendingFileRenameOperations entry must remain
                # so the next reboot still removes our entries automatically.
                if hosts_cleaned:
                    hosts_file.cancel_hosts_cleanup_on_reboot()
                with contextlib.suppress(OSError):
                    processes.PROXY_OWNER_PID_FILE.unlink(missing_ok=True)

            # Stop the asyncio server
            if self._proxy and self._loop and self._loop.is_running():
                with contextlib.suppress(Exception):
                    fut = asyncio.run_coroutine_threadsafe(self._proxy.stop(), self._loop)
                    fut.result(timeout=3.0)
            hosts_file.set_active_hosts_loopbacks(None)

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                log_buffer.log('Proxy', 'Warning: proxy thread did not stop cleanly')

    def _proxy_privilege_preflight(self, env_proxy_mode: bool) -> bool:
        if not env_proxy_mode and host_os.IS_MACOS:
            if not macos_proxy_helper.helper_is_ready():
                log_buffer.log('Error', 'The macOS proxy helper is not installed or not running')
                self._emit_proxy_start_error('macos_helper_unavailable', {})
                self._running = False
                return False
        elif (
            not env_proxy_mode
            and not host_os.is_admin()
            and not host_os.use_linux_privileged_helper()
        ):
            log_buffer.log(
                'Error',
                (
                    'Fleasion requires administrator privileges to modify the hosts file '
                    'and bind port 443.  Please run as Administrator.'
                ),
            )
            self._running = False
            return False
        return True

    def _handle_proxy_startup_cache_clear(self, env_proxy_mode: bool) -> None:
        custom_fflags_active = bool(getattr(self.config_manager, 'custom_fflags_enabled', False))
        if env_proxy_mode and is_roblox_running():
            log_buffer.log(
                'Cleanup',
                'Roblox Env Proxy mode detected Roblox already running; '
                'skipping cache clear to preserve the launch deeplink',
            )
        elif custom_fflags_active and is_roblox_running():
            log_buffer.log(
                'Cleanup',
                'Custom FastFlags are active and Roblox is already running; skipping cache clear',
            )
        elif self.config_manager.clear_cache_on_launch:
            log_buffer.log('Cleanup', 'Clear cache on launch enabled - deleting cache')

            def _delete_and_log() -> None:
                messages = delete_cache()
                for msg in messages:
                    log_buffer.log('Cache', msg)

            run_in_thread(_delete_and_log)()
        else:
            log_buffer.log('Cleanup', 'Cache clear on launch disabled - skipping')

    def _generate_proxy_startup_certificates(self) -> _ProxyCertificateState | None:
        log_buffer.log('Certificate', 'Generating/loading CA certificates...')
        t0 = time.perf_counter()
        proxy_ca_dir = proxy_certs.select_proxy_ca_dir()
        ca_paths = proxy_certs.generate_proxy_certificate(
            'CA generation failed',
            partial(generate_ca, proxy_ca_dir),
        )
        if ca_paths is None:
            self._running = False
            return None
        ca_cert_path, ca_key_path = ca_paths

        host_certs: dict[str, tuple[Path, Path]] = {}
        for host in INTERCEPT_HOSTS:
            host_cert = proxy_certs.generate_proxy_certificate(
                f'Leaf cert failed for {host}',
                partial(generate_host_cert, host, ca_cert_path, ca_key_path, proxy_ca_dir),
            )
            if host_cert is None:
                self._running = False
                return None
            host_certs[host] = host_cert

        default_cert = proxy_certs.generate_proxy_certificate(
            'Default multi-host cert failed',
            partial(
                generate_multi_host_cert,
                'intercept-default',
                INTERCEPT_HOSTS,
                ca_cert_path,
                ca_key_path,
                proxy_ca_dir,
            ),
        )
        if default_cert is None:
            self._running = False
            return None

        elapsed_ms = (time.perf_counter() - t0) * 1000
        log_buffer.log('Certificate', f'Certificates ready in {elapsed_ms:.0f} ms')
        return {
            'proxy_ca_dir': proxy_ca_dir,
            'ca_cert_path': ca_cert_path,
            'ca_key_path': ca_key_path,
            'host_certs': host_certs,
            'default_cert': default_cert,
        }

    def _configure_proxy_startup_trust(
        self,
        env_proxy_mode: bool,
        certificates: _ProxyCertificateState,
    ) -> _ProxyStartupState | None:
        ca_cert_path = certificates['ca_cert_path']
        selected_linux_client_key = self._linux_client_key()
        if self._use_splice_transport():
            log_buffer.log(
                'TLS',
                'TLS splice selected: preserving Roblox cacert.pem and skipping '
                'CA trust installation; startup will verify transport routing',
            )
            return {
                **certificates,
                'ca_pem': '',
                'selected_linux_client_key': selected_linux_client_key,
                'ca_patch_ok': True,
            }

        ca_pem = get_ca_pem(ca_cert_path)
        ca_patch_ok, ca_patch_details = roblox_ca.install_ca_into_roblox(
            ca_pem, include_studio=not env_proxy_mode
        )
        if host_os.IS_MACOS and not ca_patch_ok:
            log_buffer.log(
                'Certificate',
                'macOS Roblox CA patch verification failed; proxy startup aborted before writing hosts entries',
            )
            self._emit_proxy_start_error('macos_ca_patch_failed', ca_patch_details)
            self._running = False
            return None
        if env_proxy_mode and not ca_patch_ok:
            if not roblox_ca.env_proxy_global_ca_patch_failure_is_fatal():
                failed_count = len(roblox_ca.object_dict_list(ca_patch_details.get('failed')))
                log_buffer.log(
                    'Certificate',
                    'One or more discovered Roblox CA bundles were not launch-healthy during '
                    f'Env Proxy startup ({failed_count} failed); continuing because the actual '
                    'Player executable will be repaired and verified before relaunch',
                )
            else:
                log_buffer.log(
                    'Certificate',
                    'Roblox CA patch verification failed; Env Proxy startup aborted before relaunch',
                )
                self._emit_proxy_start_error('roblox_ca_patch_failed', ca_patch_details)
                self._running = False
                return None
        if host_os.IS_MACOS:
            trust_ok, trust_details = trust_store.install_ca_into_macos_login_keychain(
                ca_cert_path, ca_pem
            )
            if not trust_ok:
                details = dict(trust_details)
                details.setdefault('error', 'Could not trust Fleasion CA in login keychain')
                log_buffer.log(
                    'Certificate',
                    'macOS CA trust verification failed; proxy startup aborted before writing hosts entries',
                )
                self._emit_proxy_start_error('macos_ca_trust_failed', details)
                self._running = False
                return None
            log_buffer.log(
                'Certificate',
                'macOS login keychain CA trust installed'
                if trust_details.get('changed')
                else 'macOS login keychain CA trust already current',
            )
        if host_os.IS_WINDOWS and not env_proxy_mode:
            trust_store.install_ca_into_windows_root(ca_cert_path, ca_pem)
        elif host_os.IS_LINUX:
            linux_proxy_helper.install_ca_into_linux_trust(
                ca_cert_path,
                install_system=False,
            )

        return {
            **certificates,
            'ca_pem': ca_pem,
            'selected_linux_client_key': selected_linux_client_key,
            'ca_patch_ok': ca_patch_ok,
        }

    def _cleanup_stale_proxy_startup_state(self, env_proxy_mode: bool) -> bool:
        if env_proxy_mode:
            if not processes.other_proxy_owner_alive():
                oversized_hosts_details: host_os.ErrorDetails = {}
                if hosts_file.hosts_file_is_oversized(oversized_hosts_details):
                    log_buffer.log(
                        'Error',
                        'Hosts file is still too large after Env Proxy startup checks; '
                        'aborting to avoid leaving unsafe stale redirects in place',
                    )
                    self._emit_proxy_start_error('hosts_file_too_large', oversized_hosts_details)
                    self._running = False
                    return False
                if hosts_file.has_stale_hosts_entries(set(INTERCEPT_HOSTS)):
                    log_buffer.log(
                        'Error',
                        'Stale proxy hosts entries still exist while starting Roblox Env Proxy '
                        'mode; privileged cleanup was not completed. They may still redirect '
                        f'some hosts to 127.0.0.1. Hosts file: {hosts_file.HOSTS_FILE}',
                    )
                else:
                    dns.flush_dns()
            log_buffer.log(
                'Proxy',
                'Roblox Env Proxy mode active; skipping privileged relay startup',
            )
        elif host_os.use_linux_privileged_helper():
            log_buffer.log(
                'ProxyHelper',
                'Linux user-mode GUI active; privileged helper will own port 443 and hosts entries',
            )
        elif not processes.other_proxy_owner_alive():
            hosts_watchdog.delete_watchdog_task()
            stale_hosts_error_details: host_os.ErrorDetails = {}
            if not hosts_file.remove_hosts_entries(
                set(INTERCEPT_HOSTS), error_details=stale_hosts_error_details
            ):
                log_buffer.log(
                    'Error',
                    'Failed to remove stale proxy hosts entries — real CDN IPs '
                    'cannot be resolved safely.  Aborting proxy start. '
                    'If the problem persists, manually remove "# Fleasion proxy entry" '
                    f'lines from {hosts_file.HOSTS_FILE} and restart.',
                )
                if stale_hosts_error_details.get('notify_user'):
                    error_code = stale_hosts_error_details.get('error_code')
                    self._emit_proxy_start_error(
                        error_code if isinstance(error_code, str) else 'hosts_write_exhausted',
                        stale_hosts_error_details,
                    )
                self._running = False
                return False
            dns.flush_dns()
        else:
            log_buffer.log('Proxy', 'Another proxy owner is running — skipping startup cleanup')
        return True

    def _prepare_proxy_startup(self, env_proxy_mode: bool) -> _ProxyStartupState | None:
        if not self._proxy_privilege_preflight(env_proxy_mode):
            return None
        self._handle_proxy_startup_cache_clear(env_proxy_mode)
        self.prime_custom_fflag_cache()
        certificates = self._generate_proxy_startup_certificates()
        if certificates is None:
            return None
        startup = self._configure_proxy_startup_trust(env_proxy_mode, certificates)
        if startup is None:
            return None
        if not self._cleanup_stale_proxy_startup_state(env_proxy_mode):
            return None
        return startup

    async def _start_proxy_server(
        self,
        proxy: FleasionProxy,
        env_proxy_mode: bool,
        listen_port: int,
    ) -> bool:
        try:
            await proxy.start()
        except OSError as exc:
            err_text = str(exc).lower()
            native_error = getattr(exc, 'winerror', None)
            bind_error = (
                exc.errno in {10013, 10048}
                or native_error in {10013, 10048}
                or 'access' in err_text
                or 'address already in use' in err_text
                or 'only one usage of each socket address' in err_text
                or (str(listen_port) in err_text and 'bind' in err_text)
            )
            owners = processes.list_port_listeners(listen_port) if bind_error else []

            if bind_error and env_proxy_mode and host_os.IS_WINDOWS and not owners:
                fixed_port = listen_port
                try:
                    proxy.port = 0
                    await proxy.start()
                    fallback_port = int(proxy.port)
                    self._active_proxy_port = fallback_port
                    log_buffer.log(
                        'Proxy',
                        f'Fixed Env Proxy port {fixed_port} was unavailable; '
                        f'using free loopback port {fallback_port}',
                    )
                except OSError as fallback_exc:
                    log_buffer.log(
                        'Error',
                        f'Failed to bind Env Proxy fallback port after {fixed_port}: '
                        f'{fallback_exc}',
                    )
                    self._emit_proxy_start_error(
                        'port_bind_failed',
                        {
                            'port': fixed_port,
                            'owners': owners,
                            'bind_error': str(exc),
                            'fallback_error': str(fallback_exc),
                            'bind_reason': 'access_denied_or_reserved',
                        },
                    )
                    self._running = False
                    return False
            elif bind_error:
                log_buffer.log(
                    'Error',
                    f'Cannot bind local proxy backend port {listen_port}: another process is already listening.',
                )
                if owners:
                    owners_summary = '; '.join(
                        f'{owner["process_name"]} (PID {owner["pid"]}) on {owner["local_address"]}:{listen_port}'
                        for owner in owners
                    )
                    log_buffer.log('Error', f'Port {listen_port} listeners: {owners_summary}')
                self._emit_proxy_start_error(
                    'port_bind_failed',
                    {
                        'port': listen_port,
                        'owners': owners,
                        'bind_error': str(exc),
                        'bind_reason': (
                            'access_denied_or_reserved'
                            if exc.errno == 10013 or native_error == 10013 or 'access' in err_text
                            else 'already_in_use'
                        ),
                    },
                )
                self._running = False
                return False
            else:
                log_buffer.log('Error', f'Failed to start proxy: {exc}')
                self._running = False
                return False
        except Exception as exc:  # ruff: ignore[blind-except]
            log_buffer.log('Error', f'Failed to start proxy: {exc}')
            self._running = False
            return False
        return True

    async def _create_and_start_proxy_server(
        self,
        env_proxy_mode: bool,
        startup: _ProxyStartupState,
    ) -> _ProxyServerState | None:
        active_hosts = self._startup_intercept_hosts()
        self._active_intercept_hosts = set(active_hosts)
        self._log_intercept_configuration('Startup routing selection', active_hosts)
        if self._proxy_debug_enabled():
            log_buffer.log(
                'ProxyDiag',
                f'Proxy debug mode active: {self._proxy_debug_mode()} hosts={", ".join(sorted(active_hosts))}',
            )
        real_endpoints = dns.resolve_real_endpoints(active_hosts)
        upstream_setup.log_upstream_ip_coverage(active_hosts, real_endpoints)

        windows_proxy_info = detect_windows_proxy()
        system_http_proxy = detected_http_proxy(windows_proxy_info)
        upstream_setup.log_system_proxy_info(windows_proxy_info, system_http_proxy)
        manual_http_proxy = upstream_setup.manual_http_proxy_from_settings(self.config_manager)
        manual_socks5_proxy = upstream_setup.manual_socks5_proxy_from_settings(self.config_manager)
        configured_upstream_mode = self.config_manager.upstream_transport_mode
        effective_upstream_mode = self._effective_upstream_mode()
        asset_connection_limit = self.config_manager.vpn_compat_max_assetdelivery_connections
        cdn_connection_limit = self.config_manager.vpn_compat_max_cdn_connections
        upstream_setup.log_upstream_transport_settings(
            configured_mode=configured_upstream_mode,
            effective_mode=effective_upstream_mode,
            system_proxy=system_http_proxy,
            manual_http_proxy=manual_http_proxy,
            manual_socks5_proxy=manual_socks5_proxy,
            asset_limit=asset_connection_limit,
            cdn_limit=cdn_connection_limit,
        )

        self._texture_stripper = TextureStripper(self.config_manager)
        self._texture_stripper.set_cache_scraper(self.cache_scraper)
        self._apply_synthetic_cdn_default()
        scraper_ips = upstream_setup.endpoint_ip_candidates(real_endpoints)
        upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)
        scraper_http_proxy: HttpProxyConfig | None = None
        if effective_upstream_mode == UpstreamMode.SYSTEM_PROXY.value:
            scraper_http_proxy = system_http_proxy
        elif effective_upstream_mode == UpstreamMode.HTTP_CONNECT.value:
            scraper_http_proxy = manual_http_proxy
        elif effective_upstream_mode == UpstreamMode.AUTO.value:
            scraper_http_proxy = system_http_proxy or manual_http_proxy
        upstream_setup.set_cache_scraper_http_proxy_fallback(self.cache_scraper, scraper_http_proxy)

        with contextlib.suppress(Exception):
            json_viewer.AssetFetcherThread.set_scraper(self.cache_scraper)

        use_linux_helper = (not env_proxy_mode) and host_os.use_linux_privileged_helper()
        env_proxy_intercept_excluded_hosts: set[str] = set()
        if env_proxy_mode and host_os.IS_LINUX:
            env_proxy_intercept_excluded_hosts.update(self._linux_env_proxy_excluded_hosts())
        self._env_proxy_intercept_excluded_hosts = set(env_proxy_intercept_excluded_hosts)
        listen_port = (
            MACOS_PROXY_BACKEND_PORT
            if env_proxy_mode or host_os.IS_MACOS or use_linux_helper
            else PROXY_PORT
        )
        if (
            host_os.IS_LINUX
            and not env_proxy_mode
            and not use_linux_helper
            and not self._use_splice_transport()
            and not trust_store.ensure_linux_system_trust_for_hosts(
                active_hosts, startup['ca_cert_path']
            )
        ):
            self._running = False
            return None

        def on_upstream_connect_failure(host: str, error: str) -> None:
            self._emit_proxy_start_error(
                'upstream_connect_failed',
                {
                    'host': host,
                    'error': error,
                    'proxy_mode': 'env' if env_proxy_mode else 'hosts',
                    'listen_port': listen_port,
                },
            )

        proxy = FleasionProxy(
            texture_stripper=self._texture_stripper,
            cache_scraper=self.cache_scraper,
            host_certs=startup['host_certs'],
            upstream_endpoints=real_endpoints,
            default_cert=startup['default_cert'],
            port=listen_port,
            upstream_mode=effective_upstream_mode,
            system_http_proxy=system_http_proxy,
            manual_http_proxy=manual_http_proxy,
            manual_socks5_proxy=manual_socks5_proxy,
            wire_preserving_passthrough=self._effective_wire_preserving_passthrough(),
            explicit_proxy=env_proxy_mode,
            tls_splice=self._use_splice_transport(),
            splice_client_key=self._linux_client_key() if host_os.IS_LINUX else None,
            intercept_hosts=active_hosts,
            intercept_all_hosts=getattr(self, '_env_proxy_intercept_all', False),
            intercept_excluded_hosts=env_proxy_intercept_excluded_hosts,
            auto_replace_rules=self.get_auto_replace_rules(),
            ca_cert_path=startup['ca_cert_path'],
            ca_key_path=startup['ca_key_path'],
            cert_cache_dir=startup['proxy_ca_dir'],
            vpn_compat_max_assetdelivery_connections=asset_connection_limit,
            vpn_compat_max_cdn_connections=cdn_connection_limit,
            custom_fflag_modifier=getattr(self, 'custom_fflag_modifier', None),
            on_upstream_connect_failure=on_upstream_connect_failure,
            upstream_endpoint_refresher=upstream_setup.refresh_real_upstream_endpoints,
        )
        self._proxy = proxy
        with self._lock:
            interceptors = list(self._module_interceptors)
        proxy.set_module_interceptors(interceptors)
        if hasattr(proxy, 'set_intercept_match'):
            proxy.inspector.set_match(self._env_proxy_intercept_match)
        await proxy.upstreams.self_test(active_hosts)
        if not await self._start_proxy_server(proxy, env_proxy_mode, listen_port):
            return None

        if env_proxy_mode:
            self._active_proxy_port = int(proxy.port)
            listen_port = self._active_proxy_port
        hosts_file.set_active_hosts_loopbacks(
            proxy.loopback_ips_for_hosts() if host_os.IS_WINDOWS else None
        )
        return {
            'active_hosts': active_hosts,
            'use_linux_helper': use_linux_helper,
            'env_proxy_intercept_excluded_hosts': env_proxy_intercept_excluded_hosts,
            'listen_port': listen_port,
        }

    async def _verify_proxy_startup_tls(
        self,
        env_proxy_mode: bool,
        startup: _ProxyStartupState,
        server: _ProxyServerState,
    ) -> bool:
        active_hosts = server['active_hosts']
        listen_port = server['listen_port']
        if await self._run_startup_tls_self_test(
            set(active_hosts),
            startup['ca_cert_path'],
            listen_port,
            explicit_proxy=env_proxy_mode,
        ):
            return True

        if getattr(self._proxy, '_tls_splice', False):
            # The splice listener never terminates TLS locally, so synthetic
            # certificate and loopback TLS fallbacks cannot repair this failure
            attempts = list(getattr(self, '_tls_startup_attempts', []))
            log_buffer.log(
                'Error',
                'Proxy startup aborted: TLS splice upstream transport probe failed',
            )
            self._emit_proxy_start_error(
                'tls_self_test_failed',
                {
                    'hosts': sorted(active_hosts),
                    'proxy_mode': 'env' if env_proxy_mode else 'hosts',
                    'tls_attempts': attempts,
                    'error': 'TLS splice could not establish the upstream transport connection',
                },
            )
            proxy = cast('FleasionProxy', self._proxy)
            await proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            self._running = False
            return False

        probe_host = min(active_hosts)
        tls_attempts = list(getattr(self, '_tls_startup_attempts', []))
        raw_tls_attempts: list[host_os.ErrorDetails] = []
        raw_probe_ok = False
        for attempt in tls_attempts:
            loopback_host = str(attempt.get('loopback') or '127.0.0.1')
            tls_max_name = str(attempt.get('tls_max') or PROXY_TLS_MAX_VERSION.name)
            tls_max_version = getattr(
                ssl.TLSVersion,
                tls_max_name,
                PROXY_TLS_MAX_VERSION,
            )
            try:
                candidate_ok, candidate_detail = await self_tests.run_raw_tls_loopback_probe(
                    probe_host,
                    startup['ca_cert_path'],
                    startup['default_cert'][0],
                    startup['default_cert'][1],
                    loopback_host=loopback_host,
                    tls_max_version=tls_max_version,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                candidate_ok = False
                candidate_detail = f'{type(exc).__name__}: {exc}'
            raw_tls_attempts.append(
                {
                    'loopback': loopback_host,
                    'tls_max': tls_max_name,
                    'ok': candidate_ok,
                    'detail': candidate_detail,
                }
            )
            candidate_status = 'passed' if candidate_ok else 'failed'
            log_buffer.log(
                'TLS',
                f'Raw TLS loopback probe {candidate_status} for {probe_host}: '
                f'loopback={loopback_host}; tls_max={tls_max_name}; {candidate_detail}',
            )
            if candidate_ok:
                raw_probe_ok = True
                break

        memory_tls_attempts: list[host_os.ErrorDetails] = []
        memory_probe_ok = False
        seen_tls_max: set[str] = set()
        for attempt in tls_attempts:
            tls_max_name = str(attempt.get('tls_max') or PROXY_TLS_MAX_VERSION.name)
            if tls_max_name in seen_tls_max:
                continue
            seen_tls_max.add(tls_max_name)
            tls_max_version = getattr(
                ssl.TLSVersion,
                tls_max_name,
                PROXY_TLS_MAX_VERSION,
            )
            try:
                candidate_ok, candidate_detail = await self_tests.run_in_memory_tls_probe(
                    probe_host,
                    startup['ca_cert_path'],
                    startup['default_cert'][0],
                    startup['default_cert'][1],
                    tls_max_version,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                candidate_ok = False
                candidate_detail = f'{type(exc).__name__}: {exc}'
            memory_tls_attempts.append(
                {
                    'tls_max': tls_max_name,
                    'ok': candidate_ok,
                    'detail': candidate_detail,
                }
            )
            candidate_status = 'passed' if candidate_ok else 'failed'
            log_buffer.log(
                'TLS',
                f'In-memory TLS probe {candidate_status} for {probe_host}: '
                f'tls_max={tls_max_name}; {candidate_detail}',
            )
            memory_probe_ok = memory_probe_ok or candidate_ok

        if memory_probe_ok and not raw_probe_ok:
            log_buffer.log(
                'ProxyDiag',
                'OpenSSL/certificate TLS passed in memory but every tested local TCP '
                'TLS profile failed; a Windows socket/filter driver is the likely failure boundary',
            )
        await self._raise_selector_retry_for_proactor_tls_failure(raw_tls_probe_ok=raw_probe_ok)
        log_buffer.log(
            'Error',
            'Proxy startup aborted: TLS self-test failed for active intercept hosts',
        )
        self._emit_proxy_start_error(
            'tls_self_test_failed',
            {
                'hosts': sorted(active_hosts),
                'proxy_mode': 'env' if env_proxy_mode else 'hosts',
                'event_loop': type(self._loop).__name__,
                'python': platform.python_version(),
                'selector_fallback_attempted': getattr(
                    self, '_windows_selector_fallback_attempted', False
                ),
                'tls_attempts': tls_attempts,
                'raw_tls_attempts': raw_tls_attempts,
                'memory_tls_attempts': memory_tls_attempts,
                'in_memory_tls_ok': memory_probe_ok,
                'raw_tls_loopback_ok': raw_probe_ok,
            },
        )
        proxy = cast('FleasionProxy', self._proxy)
        await proxy.stop()
        hosts_file.set_active_hosts_loopbacks(None)
        self._running = False
        return False

    async def _serve_env_proxy(
        self,
        startup: _ProxyStartupState,
        server: _ProxyServerState,
    ) -> None:
        proxy = cast('FleasionProxy', self._proxy)
        active_hosts = server['active_hosts']
        listen_port = server['listen_port']
        env_proxy_intercept_excluded_hosts = server['env_proxy_intercept_excluded_hosts']
        hosts_file.set_active_hosts_loopbacks(None)
        if host_os.IS_LINUX and not self._arm_linux_env_proxy_override():
            log_buffer.log(
                'Error',
                'Linux Env Proxy startup aborted because the selected client override could not be armed',
            )
            self._emit_proxy_start_error(
                'linux_env_proxy_override_failed',
                {'client': startup['selected_linux_client_key'] or 'unknown'},
            )
            await proxy.stop()
            self._running = False
            return
        self._active_env_proxy_mode = True
        if host_os.IS_LINUX and getattr(self, '_sober_native_keylog_armed', False):
            # The native Sober libcurl keylog permits the pinned bootstrap
            # ClientSettings response to be intercepted on its first fetch.
            self._set_linux_sober_clientsettings_passthrough(enabled=False)
            self.refresh_username_spoofer_interception()
            env_proxy_intercept_excluded_hosts -= CUSTOM_FFLAGS_INTERCEPT_HOSTS
        ready_event = getattr(self, '_env_proxy_ready', None)
        if ready_event is not None:
            ready_event.set()
        if env_proxy_intercept_excluded_hosts:
            client_name = getattr(
                self._linux_client_installation(),
                'display_name',
                'Linux Roblox client',
            )
            log_buffer.log(
                'Proxy',
                f'{client_name} bootstrap hosts remain tunneled even when Proxy-tab '
                'intercept-all is enabled: '
                f'{", ".join(sorted(env_proxy_intercept_excluded_hosts))}',
            )
        proxy.inspector.clear()
        self._start_linux_sober_custom_fflag_timer()

        log_buffer.log('Info', '=' * 50)
        log_buffer.log('Info', 'Fleasion Proxy Active')
        log_buffer.log('Info', f'Proxy mode: Roblox Env Proxy ({self.roblox_env_proxy_url()})')
        log_buffer.log('Info', f'Intercepting: {", ".join(sorted(active_hosts))}')
        log_buffer.log('Info', f'Port: {listen_port}')
        log_buffer.log('Info', 'Launch Roblox through Fleasion or let Fleasion relaunch it')
        log_buffer.log('Info', '=' * 50)

        texture_stripper = self._texture_stripper
        if texture_stripper is not None:
            precheck_thread = threading.Thread(
                target=texture_stripper.precheck_replacements,
                name='ReplacementPrecheck',
                daemon=True,
            )
            precheck_thread.start()

        try:
            await proxy.serve_forever()
        except asyncio.CancelledError:
            pass
        finally:
            ready_event = getattr(self, '_env_proxy_ready', None)
            if ready_event is not None:
                ready_event.clear()
            self._stop_linux_sober_custom_fflag_timer()
            self._running = False

    async def _serve_hosts_proxy(
        self,
        startup: _ProxyStartupState,
        server: _ProxyServerState,
    ) -> None:
        proxy = cast('FleasionProxy', self._proxy)
        active_hosts = server['active_hosts']
        use_linux_helper = server['use_linux_helper']
        listen_port = server['listen_port']
        ca_patch_ok = startup['ca_patch_ok']

        if use_linux_helper:
            require_linux_system_ca = not self._use_splice_transport() and bool(
                active_hosts & MODULE_INTERCEPT_HOSTS
            )
            if not linux_proxy_helper.start_helper(
                active_hosts,
                backend_port=listen_port,
                ca_cert_path=startup['ca_cert_path'],
                require_system_ca=require_linux_system_ca,
            ):
                await proxy.stop()
                hosts_file.set_active_hosts_loopbacks(None)
                details: host_os.ErrorDetails = dict(linux_proxy_helper.last_start_error_details())
                if details.get('code') == 'linux_hosts_read_only':
                    self._emit_proxy_start_error('linux_hosts_read_only', details)
                else:
                    self._emit_proxy_start_error('linux_helper_unavailable', details)
                self._running = False
                return
            if not ca_patch_ok:
                ca_patch_ok, _ = roblox_ca.install_ca_into_roblox(startup['ca_pem'])
                if not ca_patch_ok:
                    log_buffer.log(
                        'Certificate',
                        'Linux Roblox CA patch verification failed after privileged helper ownership repair',
                    )
                    await proxy.stop()
                    hosts_file.set_active_hosts_loopbacks(None)
                    linux_proxy_helper.stop_helper()
                    self._running = False
                    return

        if self._use_splice_transport():
            relay_ok, relay_failures = await self_tests.splice_connect_probe_result(
                set(active_hosts), PROXY_PORT, explicit_proxy=False
            )
        elif host_os.IS_MACOS or use_linux_helper:
            relay_ok, relay_failures = await self_tests.run_privileged_relay_tls_self_test(
                set(INTERCEPT_HOSTS),
                startup['ca_cert_path'],
                PROXY_PORT,
            )
        else:
            relay_ok, relay_failures = True, []
        if not relay_ok:
            relay_details: host_os.ErrorDetails = {
                'relay_port': PROXY_PORT,
                'backend_port': listen_port,
                'attempts': 3,
                'tls_failures': relay_failures,
            }
            if host_os.IS_MACOS:
                helper_state = macos_proxy_helper.helper_status()
                backend_probe = macos_proxy_helper.helper_probe_backend()
                relay_details['helper_status'] = helper_state or {}
                relay_details['backend_probe'] = backend_probe
                reachable = bool(backend_probe.get('reachable'))
                probe_summary = (
                    f'reachable={"yes" if reachable else "no"}; '
                    f'backend=127.0.0.1:{backend_probe.get("backend_port", listen_port)}; '
                    f'elapsed_ms={backend_probe.get("elapsed_ms", "unknown")}'
                )
                if backend_probe.get('error'):
                    probe_summary += (
                        f'; error={backend_probe.get("error_type") or "OSError"}: '
                        f'{backend_probe.get("error")}'
                    )
                log_buffer.log('ProxyHelper', f'macOS helper backend health probe: {probe_summary}')
            log_buffer.log('ProxyHelper', 'Privileged port-443 relay TLS self-test failed')
            await proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            if use_linux_helper:
                linux_proxy_helper.stop_helper()
            self._running = False
            if host_os.IS_MACOS:
                self._emit_proxy_start_error('macos_relay_failed', relay_details)
            return

        hosts_error_details: host_os.ErrorDetails = {}
        if use_linux_helper:
            self._hosts_installed = True
        elif not hosts_file.add_hosts_entries(active_hosts, error_details=hosts_error_details):
            if hosts_error_details.get('notify_user'):
                error_code = hosts_error_details.get('error_code')
                self._emit_proxy_start_error(
                    error_code if isinstance(error_code, str) else 'hosts_write_exhausted',
                    hosts_error_details,
                )
            await proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            self._running = False
            return
        else:
            self._hosts_installed = True
            dns.flush_dns()
        if not hosts_file.verify_hosts_entries(active_hosts, error_details=hosts_error_details):
            if use_linux_helper:
                linux_proxy_helper.stop_helper()
            else:
                rollback_details: host_os.ErrorDetails = {}
                if not hosts_file.remove_hosts_entries(
                    set(INTERCEPT_HOSTS), error_details=rollback_details
                ):
                    log_buffer.log(
                        'Error',
                        'Proxy startup rollback could not remove Fleasion hosts entries: '
                        f'{rollback_details.get("error") or "unknown cleanup failure"}',
                    )
                dns.flush_dns()
            self._hosts_installed = False
            await proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            self._running = False
            return
        with contextlib.suppress(OSError):
            processes.PROXY_OWNER_PID_FILE.write_text(str(os.getpid()))
        hosts_file.schedule_hosts_cleanup_on_reboot()
        hosts_watchdog.upsert_watchdog_task()
        self._start_watchdog()
        self._start_linux_sober_custom_fflag_timer()
        hosts_ready_event = getattr(self, '_hosts_proxy_ready', None)
        if hosts_ready_event is not None:
            hosts_ready_event.set()

        log_buffer.log('Info', '=' * 50)
        log_buffer.log('Info', 'Fleasion Proxy Active')
        log_buffer.log('Info', f'Intercepting: {", ".join(sorted(active_hosts))}')
        log_buffer.log('Info', f'Port: {PROXY_PORT}')
        if host_os.IS_MACOS:
            log_buffer.log('Info', f'Unprivileged backend port: {listen_port}')
        log_buffer.log('Info', 'Launch Roblox')
        log_buffer.log('Info', '=' * 50)

        texture_stripper = self._texture_stripper
        if texture_stripper is not None:
            precheck_thread = threading.Thread(
                target=texture_stripper.precheck_replacements,
                name='ReplacementPrecheck',
                daemon=True,
            )
            precheck_thread.start()
            threading.Thread(
                target=texture_stripper.precheck_anim_rigs,
                name='AnimRigPrecheck',
                daemon=True,
            ).start()

        try:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await proxy.serve_forever()
        finally:
            hosts_ready_event = getattr(self, '_hosts_proxy_ready', None)
            if hosts_ready_event is not None:
                hosts_ready_event.clear()
            self._stop_linux_sober_custom_fflag_timer()
            if self._hosts_installed:
                self._stop_watchdog()
                cleanup_details: host_os.ErrorDetails = {}
                hosts_cleaned = hosts_file.remove_hosts_entries(
                    set(INTERCEPT_HOSTS), error_details=cleanup_details
                )
                if not hosts_cleaned:
                    log_buffer.log(
                        'Error',
                        'Proxy worker shutdown could not remove Fleasion hosts entries; '
                        f'they may still redirect traffic: {cleanup_details.get("error") or "unknown cleanup failure"}',
                    )
                self._hosts_installed = False
                dns.flush_dns()
                if hosts_cleaned:
                    hosts_file.cancel_hosts_cleanup_on_reboot()
                with contextlib.suppress(OSError):
                    processes.PROXY_OWNER_PID_FILE.unlink(missing_ok=True)
            with contextlib.suppress(Exception):
                await proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            self._running = False
            self._loop = None

    async def _run_proxy(self) -> None:
        self._running = True
        self._loop = asyncio.get_running_loop()
        env_proxy_mode = self._use_env_proxy_mode()
        if host_os.IS_LINUX:
            self._active_linux_client_installation = (
                roblox_installs.selected_linux_client_installation()
            )
            self._active_linux_client_key = getattr(
                self._active_linux_client_installation,
                'key',
                None,
            )
        self._install_proxy_loop_diagnostics(self._loop, env_proxy_mode)

        startup = self._prepare_proxy_startup(env_proxy_mode)
        if startup is None:
            return

        if not env_proxy_mode:
            # Enable Sober's native key log before selecting routes and before
            # the privileged helper installs /etc/hosts. ClientSettings is then
            # part of the initially verified host set, avoiding a race between
            # proxy readiness and the helper's asynchronous route updates.
            self._arm_linux_hosts_sober_native_keylog()

        server = await self._create_and_start_proxy_server(env_proxy_mode, startup)
        if server is None:
            return

        if not await self._verify_proxy_startup_tls(env_proxy_mode, startup, server):
            return

        if env_proxy_mode:
            await self._serve_env_proxy(startup, server)
            return
        await self._serve_hosts_proxy(startup, server)
