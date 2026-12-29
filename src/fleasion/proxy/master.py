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
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, TypedDict, TypeIs

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.config.settings import Settings
    from fleasion.config.settings_file import SettingsFile
    from fleasion.proxy.replacement_index import ReplacementSource
    from fleasion.utils.linux.client_registry import LinuxClientInstallation

    from .types import (
        AutoReplaceRule as AutoReplaceRule,
        ModuleInterceptor as _ModuleInterceptor,
        ProxyRequestLogEntry as ProxyRequestLogEntry,
    )

from fleasion.cache.cache_manager import CacheManager
from fleasion.config.types import ProxyDebugMode, ProxyMode
from fleasion.proxy.options import RuntimeOptions
from fleasion.proxy.types import ProxyStartError
from fleasion.utils import (
    MACOS_PROXY_BACKEND_PORT,
    PROXY_PORT,
    delete_cache,
    format_count,
    is_roblox_running,
    log_buffer,
    run_in_thread,
)
from fleasion.utils.formats.json_types import is_object_dict
from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.macos import proxy_helper as macos_proxy_helper
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.utils.security.certs import (
    generate_ca,
    generate_host_cert,
    generate_multi_host_cert,
    get_ca_pem,
)
lazy from fleasion.gui import json_viewer
lazy from fleasion.utils.linux import desktop as platform_linux, proxy_helper as linux_proxy_helper
lazy from libfleasion import keyscan

from .addons import (
    CacheScraper,
    CustomFFlagModifier,
    JoinedGames,
    ProfilePictureSpoofer,
    TextureStripper,
    UsernameSpoofer,
)
from .errors import run_isolated
from .inspection.traffic import TrafficInspector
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
from .runtime.ca_guard import RobloxCaGuard
from .runtime.event_loop import RetryWithSelectorError, WindowsLoopFallback
from .runtime.linux_client import LinuxClientSession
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
    windows_tcp,
)
from .system.windows_proxy import detect_windows_proxy, detected_http_proxy
from .transport.tls import PROXY_TLS_MAX_VERSION
from .transport.upstream import HttpProxyConfig, UpstreamEndpoint, UpstreamMode

logger = logging.getLogger(__name__)

type _CancelCheck = Callable[[], bool]

# How long stop() waits for the worker, which may be inside a blocking call
_WORKER_EXIT_SECONDS = 5.0

# Linux clients whose TLS keys the proxy can read, so it can splice their TLS


class _ProxyCertificateState(TypedDict):
    proxy_ca_dir: Path
    ca_cert_path: Path
    ca_key_path: Path
    host_certs: dict[str, tuple[Path, Path]]
    default_cert: tuple[Path, Path]


class _ProxyStartupState(_ProxyCertificateState):
    ca_pem: str
    selected_linux_client_key: LinuxClientKey | None
    ca_patch_ok: bool


class _ProxyServerState(TypedDict):
    active_hosts: set[str]
    use_linux_helper: bool
    env_proxy_intercept_excluded_hosts: set[str]
    listen_port: int


def _is_auto_replace_rule(value: object) -> TypeIs[AutoReplaceRule]:
    if not is_object_dict(value):
        return False
    enabled = value.get('enabled')
    if enabled is not None and not isinstance(enabled, bool):
        return False
    string_fields = ('direction', 'host_filter', 'path_filter', 'type', 'match', 'replacement')
    return all(field not in value or isinstance(value[field], str) for field in string_fields)


def _hosts_start_error(details: host_os.ErrorDetails) -> ProxyStartError:
    """The start error a failed hosts file write reported, by default an exhausted write."""
    code = details.get('error_code')
    if isinstance(code, str) and code in ProxyStartError:
        return ProxyStartError(code)
    return ProxyStartError.HOSTS_WRITE_EXHAUSTED


class ProxyMaster:
    """Manages the Fleasion proxy lifecycle."""

    def __init__(
        self,
        settings: Settings,
        replacements: ReplacementSource,
        on_proxy_start_error: Callable[[ProxyStartError, host_os.ErrorDetails], None] | None = None,
        *,
        settings_file: SettingsFile | None = None,
        runtime: RuntimeOptions | None = None,
    ) -> None:
        self.settings = settings
        self.replacements = replacements
        self.runtime = runtime or RuntimeOptions()
        self._on_proxy_start_error = on_proxy_start_error
        if host_os.IS_LINUX and not platform_linux.recover_stale_linux_client_env_proxy_override():
            log_buffer.log(
                'Launcher',
                'Could not recover a stale Linux Env Proxy override during startup; '
                'the persisted ownership marker was kept for a later retry',
            )
        self.cache_manager = CacheManager(settings)

        # Singleton addon instances - GUI holds references to these directly
        self.cache_scraper = CacheScraper(self.cache_manager)
        self.cache_scraper.set_enabled(False)

        # Wire scraper into cache_manager for private asset downloads
        self.cache_manager.set_scraper(self.cache_scraper)
        self.username_spoofer = UsernameSpoofer(settings)
        self.profile_picture_spoofer = ProfilePictureSpoofer(settings)
        self.custom_fflag_modifier = CustomFFlagModifier(settings, settings_file=settings_file)

        self.joined_games = JoinedGames()

        self._module_interceptors: list[_ModuleInterceptor] = [
            self.joined_games,
            self.username_spoofer,
            self.profile_picture_spoofer,
        ]
        self._init_runtime_state()

    def _init_runtime_state(self, linux_client: LinuxClientSession | None = None) -> None:
        """Set the per-run state and collaborators, separate from the addons.

        Tests that build a proxy without its addons call this directly.
        """
        self._texture_stripper: TextureStripper | None = None
        self._proxy: FleasionProxy | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._lock = threading.Lock()

        # Set by stop() until the next worker takes over
        self._start_pending = False
        self._stop_requested = threading.Event()
        self._startup_task: asyncio.Task[object] | None = None

        # Listener and its startup checks
        self._active_proxy_port: int | None = None
        self._env_proxy_loopback_host = '127.0.0.1'
        self._active_local_tls_max_version = PROXY_TLS_MAX_VERSION
        self._tls_startup_attempts: list[host_os.ErrorDetails] = []
        self._env_proxy_ready = threading.Event()
        self._hosts_proxy_ready = threading.Event()
        self._loop_fallback = WindowsLoopFallback()

        # Routing mode and the hosts it intercepts
        self._hosts_installed = False
        self._active_env_proxy_mode = False
        self._active_intercept_hosts: set[str] = set(BASE_INTERCEPT_HOSTS)

        # A feature changed after a startup had already chosen its hosts
        self._refresh_after_startup = False
        self._env_proxy_intercept_excluded_hosts: set[str] = set()
        self._env_proxy_intercept_match = ''
        self._roblox_player_running = False

        # In-memory only, on purpose - never read from or written to
        # the settings, so it always resets to False on every app launch
        self._env_proxy_intercept_all = False

        # macOS Hosts File routing is global: authorize it only for an owned guest
        self._macos_managed_hosts_armed = False
        self._macos_managed_hosts_generation = 0
        self._macos_managed_hosts_lock = threading.RLock()

        # Collaborators
        self.inspector = TrafficInspector()
        """The Proxy tab's request log and held traffic, kept across listener restarts."""

        self.linux_client = linux_client or LinuxClientSession.for_platform()
        self._heartbeat = hosts_watchdog.Heartbeat(
            partial(self._emit_proxy_start_error, ProxyStartError.MACOS_HELPER_LOST, {})
        )
        self.ca_guard = RobloxCaGuard(
            self._use_splice_transport, self._refresh_proxy_ips_for_cert_repair
        )

    @property
    def is_running(self) -> bool:
        return self._running or self._start_pending

    def verified_sober_session_identity(self) -> tuple[str, str] | None:
        """Return the Sober instance that actually sent decrypted proxy traffic."""
        if (
            not host_os.IS_LINUX
            or self.linux_client.key is not LinuxClientKey.SOBER
            or not self.linux_client.sober_env_proxy_override_active
        ):
            return None
        proxy = self._proxy
        if proxy is None:
            return None
        return proxy.splice.verified_sober_identity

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
        return self.runtime.proxy_debug is not None

    def _proxy_debug_mode(self) -> ProxyDebugMode:
        return self.runtime.proxy_debug or ProxyDebugMode.FULL

    def _effective_upstream_mode(self) -> UpstreamMode:
        if self._proxy_debug_enabled() and self._proxy_debug_mode() is ProxyDebugMode.SYSTEM_PROXY:
            return UpstreamMode.SYSTEM_PROXY
        return self.settings.upstream_transport_mode

    def _use_env_proxy_mode(self) -> bool:
        return self.settings.proxy_mode is ProxyMode.ENV

    @staticmethod
    def _has_active_linux_splice_target(splice_env: str) -> bool:
        backend_env = os.environ.get('FLEASION_SPLICE_BACKEND', '').strip().lower()
        if splice_env in LinuxClientKey or backend_env:
            return True
        if keyscan.find_rosemary_pid() is not None:
            return True
        if keyscan.find_android_community_process() is not None:
            return True
        return keyscan.find_sober_pid() is not None

    def _use_splice_transport(self) -> bool:
        """Whether TLS is spliced to the client's own keys rather than re-encrypted."""
        splice_env = os.environ.get('FLEASION_SPLICE', '1').strip().lower()
        if splice_env in {'0', 'false', 'no', 'off'}:
            return False
        if host_os.IS_WINDOWS:
            return True
        if host_os.IS_MACOS:
            return self.settings.macos_rosemary_enabled
        if not host_os.IS_LINUX:
            return False
        return self._linux_splice_client_selected() or self._has_active_linux_splice_target(
            splice_env
        )

    def _linux_splice_client_selected(self) -> bool:
        """Whether the configured Linux client supports splicing.

        Proxy startup normally precedes Player startup, so the backend follows
        the configured client rather than only a running process.
        """
        key = self.linux_client.key
        if key is None:
            selected = roblox_installs.selected_linux_client_installation()
            key = selected.key if selected is not None else None
        return key in LinuxClientKey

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
        host = self._env_proxy_loopback_host
        url_host = f'[{host}]' if ':' in host else host
        return f'http://{url_host}:{port}'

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
            or not self._running
            or not self.wait_for_hosts_proxy_ready(timeout=0.0)
        ):
            return False
        key = installation.key
        previous = self.linux_client.key
        if key == previous:
            # Auto may have identified Sober before its launch arguments were
            # observable. Retry arming only for a later verified generation.
            if (
                key is LinuxClientKey.SOBER
                and replay_sober
                and not self.linux_client.hosts_keylog_active
            ):
                if not self.linux_client.arm_hosts_sober_keylog(
                    splice=self._use_splice_transport(),
                    installation=installation,
                    allow_running_for_replay=True,
                ):
                    return False
                self.refresh_username_spoofer_interception()
            return True
        proxy = self._proxy
        loop = self._loop
        if proxy is None or loop is None or not loop.is_running():
            return False

        armed_new = False
        if key is LinuxClientKey.SOBER and replay_sober:
            was_armed = self.linux_client.hosts_keylog_active
            armed = self.linux_client.arm_hosts_sober_keylog(
                splice=self._use_splice_transport(),
                installation=installation,
                allow_running_for_replay=True,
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
                self.linux_client.clear_hosts_sober_keylog()
            return False
        self.linux_client.select(installation)
        # The fallback ClientSettings arm timer is tied to a specific client
        # generation. Rebuild it after an Auto switch (or stop it for Rosemary).
        self.linux_client.stop_clientsettings_timer()
        self.linux_client.start_clientsettings_timer(self._on_clientsettings_ready)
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
    async def _switch_hosts_splice_client_on_loop(
        proxy: FleasionProxy, key: LinuxClientKey
    ) -> bool:
        """Serialize provider replacement with incoming TLS handshakes."""
        return proxy.splice.switch_client(key)

    def arm_linux_hosts_sober_keylog_if_idle(self) -> bool:
        """Prepare Sober's next launch after an unreplayable active session exits."""
        if (
            not host_os.IS_LINUX
            or self._use_env_proxy_mode()
            or self.linux_client.key is not LinuxClientKey.SOBER
            or not self.wait_for_hosts_proxy_ready(timeout=0.0)
        ):
            return False
        if self.linux_client.hosts_keylog_active:
            return True
        if not self.linux_client.arm_hosts_sober_keylog(splice=self._use_splice_transport()):
            return False
        self.refresh_username_spoofer_interception()
        return True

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

    def get_env_proxy_intercept_match(self) -> str:
        """Return the session's active request/URL auto-intercept filter."""
        return str(self._env_proxy_intercept_match)

    def set_env_proxy_intercept_match(self, text: str) -> None:
        """Interception is armed purely by this being non-empty text - nothing else gates it."""
        previous = self.get_env_proxy_intercept_match()
        self._env_proxy_intercept_match = text
        self.inspector.set_match(text)
        if bool(previous) != bool(text):
            log_buffer.log(
                'Proxy',
                'Automatic request interception '
                f'{"enabled" if text else "disabled"} (session-only)',
            )

    def get_env_proxy_intercept_all(self) -> bool:
        """Return the current session's Intercept All setting for UI synchronization."""
        return bool(self._env_proxy_intercept_all)

    def set_env_proxy_intercept_all(self, enabled: bool) -> None:
        """Toggle whether hosts outside Fleasion's own feature set also get
        decrypted/logged. Deliberately not persisted anywhere - this always
        starts back at False on every launch, regardless of what it was
        last set to.
        """
        old_value = self.get_env_proxy_intercept_all()
        self._env_proxy_intercept_all = bool(enabled)
        if self._proxy is not None:
            self._proxy.intercept.all_hosts = bool(enabled)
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
        # Copies, so editing a rule can't change the stored one before it's saved
        return [
            rule.copy() for rule in self.settings.auto_replace_rules if _is_auto_replace_rule(rule)
        ]

    def set_auto_replace_rules(self, rules: list[AutoReplaceRule]) -> None:
        self.settings.auto_replace_rules = [
            {key: value for key, value in rule.items() if isinstance(value, str | bool)}
            for rule in rules
        ]
        if self._proxy is not None:
            self._proxy.auto_replace_rules = self.get_auto_replace_rules()

    def replay_env_proxy_request(self, entry_id: int) -> bool:
        """Resend a captured/edited request fresh, overwriting that SAME
        entry's request/response fields in place - not a new row.
        Fire-and-forget from the GUI's side; the row updates once the
        round-trip completes.
        """
        if self._proxy is None or self._loop is None or not self._loop.is_running():
            return False
        entry = self.inspector.find(entry_id)
        if entry is None:
            return False
        host = entry.get('host')
        if not host:
            return False
        raw = entry.get('request_raw')
        if not raw:
            return False
        asyncio.run_coroutine_threadsafe(
            self._proxy.replay_request(entry_id, bytes(raw), host), self._loop
        )
        return True

    def _effective_wire_preserving_passthrough(self) -> bool:
        if self._proxy_debug_enabled() and self._proxy_debug_mode() is ProxyDebugMode.PASSTHROUGH:
            return True
        if host_os.IS_MACOS or host_os.use_linux_privileged_helper():
            # Helper/relay platforms keep their existing passthrough behavior.
            # Do not use this as evidence that Windows should enable it globally.
            return True
        return self.settings.wire_preserving_passthrough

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
            self._proxy.module_interceptors = interceptors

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
            self._proxy.module_interceptors = interceptors

    def _desired_intercept_hosts(self) -> set[str]:
        if self._proxy_debug_enabled():
            match self._proxy_debug_mode():
                case ProxyDebugMode.GAMEJOIN:
                    hosts = {GAMEJOIN_HOST}
                case ProxyDebugMode.ASSET_DELIVERY:
                    hosts = {GAMEJOIN_HOST, ASSET_DELIVERY_HOST}
                case ProxyDebugMode.CDN:
                    hosts = {GAMEJOIN_HOST, ASSET_DELIVERY_HOST, *CDN_HOSTS}
                case _:
                    hosts = set(BASE_INTERCEPT_HOSTS)
        else:
            hosts = set(BASE_INTERCEPT_HOSTS)
        if self.username_spoofer.is_enabled():
            hosts.update(USERNAME_SPOOFER_INTERCEPT_HOSTS)
        if self.profile_picture_spoofer.is_enabled():
            hosts.update(PROFILE_PICTURE_SPOOFER_INTERCEPT_HOSTS)
        if (
            self.custom_fflag_modifier.is_enabled()
            and self.linux_client.clientsettings_routes_ready()
        ):
            hosts.update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        return hosts

    def _log_intercept_configuration(self, reason: str, hosts: set[str]) -> None:
        """Log the feature state that selected the currently routed host set.

        The startup TLS self-test covers this same active route set, so the
        log reports the routes that were actually tested and selected.
        """
        custom_fflags_enabled = self.custom_fflag_modifier.custom_flags_enabled()
        username_spoofer_enabled = self.username_spoofer.is_enabled()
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

    def _on_clientsettings_ready(self, ready: bool) -> None:
        """Route ClientSettings through interception once the bootstrap fetch passed."""
        self._set_linux_sober_clientsettings_passthrough(enabled=not ready)
        self.refresh_username_spoofer_interception()

    def _set_linux_sober_clientsettings_passthrough(self, enabled: bool) -> None:
        """Keep Sober's pinned ClientSettings bootstrap outside TLS interception."""
        if self._proxy is None:
            return
        excluded_hosts = set(self._env_proxy_intercept_excluded_hosts)
        if enabled:
            excluded_hosts.update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        else:
            excluded_hosts.difference_update(CUSTOM_FFLAGS_INTERCEPT_HOSTS)
        self._env_proxy_intercept_excluded_hosts = excluded_hosts
        self._proxy.intercept.excluded_hosts = excluded_hosts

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
        real_endpoints = env_proxy.upstreams.endpoints_for_hosts(retained_hosts)
        added_endpoints = dns.resolve_real_endpoints(added_hosts) if added_hosts else {}
        real_endpoints.update(added_endpoints)
        upstream_setup.set_proxy_upstream_endpoints(env_proxy, real_endpoints)
        env_proxy.intercept.hosts = frozenset(desired_hosts)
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
        real_endpoints = proxy.upstreams.endpoints_for_hosts(retained_hosts)
        missing_retained_hosts = retained_hosts - set(real_endpoints)
        if missing_retained_hosts:
            log_buffer.log(
                'Hosts',
                'Keeping existing intercept routes unchanged because their upstream '
                f'endpoints are unavailable: {", ".join(sorted(missing_retained_hosts))}',
            )
            return
        added_endpoints = dns.resolve_real_endpoints(added_hosts) if added_hosts else {}
        real_endpoints.update(added_endpoints)
        upstream_setup.log_upstream_ip_coverage(desired_hosts, real_endpoints)

        if host_os.use_linux_privileged_helper():
            if not linux_proxy_helper.update_helper_hosts(desired_hosts):
                log_buffer.log(
                    'Hosts',
                    'Failed to request Linux helper proxy hosts update',
                )
                return
            # The helper changes /etc/hosts, but the direct splice listener
            # separately rejects SNI names outside its interception allowlist.
            # Install upstream routes before accepting the newly redirected hosts.
            upstream_setup.set_proxy_upstream_endpoints(proxy, real_endpoints)
            proxy.intercept.hosts = frozenset(desired_hosts)
            self._active_intercept_hosts = set(desired_hosts)
            scraper_ips = upstream_setup.endpoint_ip_candidates(real_endpoints)
            if scraper_ips:
                upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)
            log_buffer.log(
                'Hosts',
                f'Requested Linux helper intercept update: {", ".join(sorted(desired_hosts))}',
            )
            return

        # Full cleanup also removes stale entries from older versions. A live
        # feature toggle must preserve the other routes in the same file.
        if not hosts_file.add_hosts_entries(desired_hosts, removed_hosts=removed_hosts):
            log_buffer.log('Hosts', 'Failed to update active proxy hosts entries')
            return
        dns.flush_dns()
        if not hosts_file.verify_hosts_entries(desired_hosts):
            log_buffer.log('Hosts', 'Failed to verify active proxy hosts entries')
            return

        upstream_setup.set_proxy_upstream_endpoints(proxy, real_endpoints)
        proxy.intercept.hosts = frozenset(desired_hosts)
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
            proxy = self._proxy
            if proxy is None or not (self._active_env_proxy_mode or self._hosts_installed):
                self._refresh_after_startup = True
                return
            if desired_hosts == self._active_intercept_hosts:
                return
            if self._active_env_proxy_mode:
                self._refresh_env_proxy_interception_locked(desired_hosts, proxy)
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
            proxy = self._proxy
            # Another thread can stop the proxy while system trust is updated
            # pyright cannot see the other thread clearing the proxy under this lock
            if not self._hosts_installed or proxy is None:  # pyright: ignore[reportUnnecessaryComparison]
                self._refresh_after_startup = True
                return
            if desired_hosts == self._active_intercept_hosts:
                return

            self._refresh_hosts_interception_locked(desired_hosts, proxy)

    def _apply_changes_made_during_startup(self) -> None:
        """Route features that were changed while the listener was starting."""
        if self._refresh_after_startup:
            self._refresh_after_startup = False

            # It may look up addresses, which must not hold up the listener
            run_in_thread(self.refresh_username_spoofer_interception)()

    def refresh_custom_fflag_interception(self) -> None:
        """Apply the current custom FastFlag proxy toggle immediately."""
        self.prime_custom_fflag_cache()
        self.refresh_username_spoofer_interception()

    def prepare_custom_fflags_for_player_launch(self) -> None:
        """Arm one fresh custom-FFlag response for the next Player launch."""
        custom_modifier = self.custom_fflag_modifier
        enabled = custom_modifier.is_enabled()
        if enabled:
            custom_modifier.prepare_for_player_launch()
        custom_modifier.prime_startup_flag_cache()
        if enabled:
            log_buffer.log(
                'CustomFFlags',
                'Armed a fresh ClientSettings response for Roblox Player launch',
            )

    def rearm_custom_fflag_delivery_for_player_launch(self) -> None:
        """Re-arm network delivery after the outgoing Player is fully stopped."""
        if self.custom_fflag_modifier.is_enabled():
            self.custom_fflag_modifier.prepare_for_player_launch()

    def prime_custom_fflag_cache(self, *, allow_running: bool = False) -> bool:
        """Preload startup-only custom FastFlags for the next Player launch."""
        if is_roblox_running() and not allow_running:
            return False
        return self.custom_fflag_modifier.prime_startup_flag_cache()

    def _require_proxy(self) -> FleasionProxy:
        """The listener of the current run, which startup creates before serving."""
        if self._proxy is None:
            msg = 'Proxy listener has not been created'
            raise RuntimeError(msg)
        return self._proxy

    def _emit_proxy_start_error(self, code: ProxyStartError, details: host_os.ErrorDetails) -> None:
        """Forward startup failures to the app layer for user-facing dialogs."""
        callback = self._on_proxy_start_error
        if callback is None:
            return
        run_isolated(
            lambda: callback(code, details),
            lambda exc: log_buffer.log(
                'Error', f'Failed to dispatch proxy startup error callback: {exc}'
            ),
        )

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

    def _run_next_worker(self, previous: threading.Thread | None) -> None:
        """Run a started proxy once the previous worker has cleaned up after itself."""
        if previous is not None:
            previous.join()
        with self._lock:
            # stop() was called while this worker waited
            if not self._start_pending:
                return
            self._start_pending = False
            self._stop_requested.clear()
            self._running = True
        self._run_proxy_worker()

    def _run_proxy_worker(self) -> None:
        try:
            self._loop_fallback.run(self._run_proxy)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - Thread boundary, nothing above reports it
            log_buffer.log('Error', f'Proxy failed: {exc}')
            self._running = False
        finally:
            # Flatpak overrides outlive this process.  Always disarm the exact
            # client captured by this worker, including when serve_forever()
            # returns unexpectedly or startup aborts after flags were primed.
            self.linux_client.cleanup()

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

        if self._proxy is not None and self._proxy.tls_splice:
            proxy = self._proxy
            if host_os.IS_WINDOWS and not explicit_proxy:
                # Match the probe sockets, ignoring unrelated traffic on the same listener
                connected: set[int] = set()
                accepted: set[int] = set()
                proxy.connections.startup_peer_ports = accepted
                try:
                    ok, failures = await self_tests.splice_connect_probe_result(
                        hosts, port, explicit_proxy=False, connected_ports=connected
                    )
                finally:
                    proxy.connections.startup_peer_ports = None
                matched = len(connected & accepted)
                log_buffer.log(
                    'ProxyDiag',
                    f'Hosts startup on 127.0.0.1:{port}: TCP connected={len(connected)}, '
                    f'accepted by Fleasion={matched}, routes={len(hosts)}',
                )
                self._loop_fallback.missed_loopback_accept = (
                    not ok and bool(connected) and matched == 0
                )
            else:
                ok, failures = await self_tests.splice_connect_probe_result(
                    hosts, port, explicit_proxy=explicit_proxy
                )
            self._tls_startup_attempts = [
                {
                    'loopback': '127.0.0.1',
                    'mode': 'splice_connect',
                    'ok': ok,
                    'handshake_timeout': any(
                        ': TimeoutError:' in failure and 'handshake' in failure.lower()
                        for failure in failures
                    ),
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
                proxy.tls.set_max_version(tls_max_version)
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
        """Tear down a listener a broken Proactor loop failed, then ask for a retry."""
        reason = self._loop_fallback.retry_reason(self._loop, raw_tls_probe_ok=raw_tls_probe_ok)
        if reason is None:
            return
        log_buffer.log(
            'ProxyDiag',
            f'TLS startup self-test failed after {reason}; cleaning up the failed '
            'listener before Selector retry',
        )
        try:
            if self._proxy is not None:
                await self._proxy.stop()
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - The retry must run regardless
            log_buffer.log('ProxyDiag', f'Failed listener cleanup reported: {exc}')
        self._proxy = None
        self._active_proxy_port = None
        self._env_proxy_ready.clear()
        hosts_file.set_active_hosts_loopbacks(None)
        self._running = False
        raise RetryWithSelectorError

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
        if host_os.IS_MACOS and not self.settings.macos_rosemary_enabled:
            log_buffer.log('Proxy', 'macOS proxy requires an opted-in managed Rosemary launch')
            return
        if (
            host_os.IS_MACOS
            and not self._use_env_proxy_mode()
            and not self._macos_managed_hosts_armed
        ):
            log_buffer.log('Proxy', 'macOS Hosts File routing deferred until managed Roblox launch')
            return
        with self._lock:
            if self._running or self._start_pending:
                return
            self._env_proxy_ready.clear()
            self._hosts_proxy_ready.clear()
            self._active_proxy_port = None
            self._env_proxy_loopback_host = '127.0.0.1'
            self._active_local_tls_max_version = PROXY_TLS_MAX_VERSION
            self._tls_startup_attempts = []

            self._start_pending = True
            self._thread = threading.Thread(
                target=self._run_next_worker,
                args=(self._thread,),
                daemon=True,
                name='fleasion-proxy',
            )
            self._thread.start()

    def restart_for_mode_switch(self) -> None:
        """Live-swap the running proxy to a new mode without restarting the
        app. The mode change (self.settings.proxy_mode) must already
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
        self._env_proxy_ready.clear()
        self._hosts_proxy_ready.clear()
        if self._texture_stripper is not None:
            self._texture_stripper.reset_routes('proxy stop')
        # Profile pictures are application-scoped, not bound to a proxy listener
        # Preserve selected-account identity and already-advertised CDN routes
        # across mode switches; final application teardown calls shutdown()
        self.linux_client.stop_clientsettings_timer()
        self.linux_client.cleanup()
        with self._lock:
            # A worker takes over, installs its hosts entries and starts to serve
            # under this lock too, so it either sees the request or gets stopped below
            self._start_pending = False
            self._stop_requested.set()
            if not self._running and not (self._thread and self._thread.is_alive()):
                return
            log_buffer.log('Proxy', 'Stopping proxy...')
            self._active_env_proxy_mode = False

            # Clean up hosts file first so Roblox stops routing to us immediately
            if self._hosts_installed:
                self._remove_hosts()

            hosts_file.set_active_hosts_loopbacks(None)
            proxy, loop, thread = self._proxy, self._loop, self._thread

            # The worker is on its way out, so a new start may already queue behind it
            self._running = False

        # Without the lock, since the worker takes it while it starts up
        if loop is not None and loop.is_running():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._cancel_startup)
            if proxy is not None:
                with contextlib.suppress(Exception):
                    fut = asyncio.run_coroutine_threadsafe(proxy.stop(), loop)
                    fut.result(timeout=3.0)

        if thread is not None and thread.is_alive():
            thread.join(timeout=_WORKER_EXIT_SECONDS)
            if thread.is_alive():
                log_buffer.log(
                    'Proxy',
                    'Proxy startup is still busy; it stops as soon as its current step ends',
                )

    #
    # Abandoning a startup
    #

    def _cancel_startup(self) -> None:
        """Interrupt a startup that waits for the network. Runs on the worker's loop."""
        if self._startup_task is not None:
            self._startup_task.cancel()

    def _raise_if_stopping(self) -> None:
        """End the startup between two blocking steps once stop() was called."""
        if self._stop_requested.is_set():
            raise asyncio.CancelledError

    def _finish_startup(self, *, env_proxy_mode: bool) -> None:
        """From here on, stop() ends the worker by closing its listeners."""
        with self._lock:
            self._raise_if_stopping()
            self._startup_task = None
            self._active_env_proxy_mode = env_proxy_mode

    async def _abandon_startup(self) -> None:
        """Undo what a stopped startup had set up so far."""
        log_buffer.log('Proxy', 'Proxy startup stopped')
        if self._proxy is not None:
            with contextlib.suppress(Exception):
                await self._proxy.stop()
        hosts_file.set_active_hosts_loopbacks(None)
        self._running = False

    def _proxy_privilege_preflight(self, env_proxy_mode: bool) -> bool:
        if not env_proxy_mode and host_os.IS_MACOS:
            if not macos_proxy_helper.helper_is_ready():
                log_buffer.log('Error', 'The macOS proxy helper is not installed or not running')
                self._emit_proxy_start_error(ProxyStartError.MACOS_HELPER_UNAVAILABLE, {})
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
        custom_fflags_active = self.settings.custom_fflags_enabled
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
        elif self.settings.clear_cache_on_launch:
            log_buffer.log('Cleanup', 'Clear cache on launch enabled - deleting cache')

            def _delete_and_log() -> None:
                for msg in delete_cache().messages:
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
        selected_linux_client_key = self.linux_client.key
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
            self._emit_proxy_start_error(ProxyStartError.MACOS_CA_PATCH_FAILED, ca_patch_details)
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
                self._emit_proxy_start_error(
                    ProxyStartError.ROBLOX_CA_PATCH_FAILED, ca_patch_details
                )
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
                self._emit_proxy_start_error(ProxyStartError.MACOS_CA_TRUST_FAILED, details)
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

    def _check_env_proxy_hosts_file(self) -> bool:
        """Look for leftover entries, and refuse only a large file that has some.

        Env Proxy never uses the hosts file, so its size alone does not matter.
        """
        try:
            stale = hosts_file.has_stale_hosts_entries(set(INTERCEPT_HOSTS))
        except OSError as exc:
            log_buffer.log(
                'Error',
                'The hosts file could not be checked for old proxy entries, which may '
                f'still redirect some hosts to 127.0.0.1: {exc}',
            )
            return True
        if not stale:
            dns.flush_dns()
            return True

        oversized_hosts_details: host_os.ErrorDetails = {}
        if hosts_file.hosts_file_is_oversized(oversized_hosts_details):
            log_buffer.log(
                'Error',
                'A large hosts file still has old proxy entries after Env Proxy startup '
                'checks; aborting to avoid leaving unsafe stale redirects in place',
            )
            oversized_hosts_details['proxy_mode'] = ProxyMode.ENV
            self._emit_proxy_start_error(
                ProxyStartError.HOSTS_FILE_TOO_LARGE, oversized_hosts_details
            )
            return False

        log_buffer.log(
            'Error',
            'Stale proxy hosts entries still exist while starting Roblox Env Proxy '
            'mode; privileged cleanup was not completed. They may still redirect '
            f'some hosts to 127.0.0.1. Hosts file: {hosts_file.HOSTS_FILE}',
        )
        return True

    def _cleanup_stale_proxy_startup_state(self, env_proxy_mode: bool) -> bool:
        if env_proxy_mode:
            if not processes.other_proxy_owner_alive() and not self._check_env_proxy_hosts_file():
                self._running = False
                return False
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
                    self._emit_proxy_start_error(
                        _hosts_start_error(stale_hosts_error_details),
                        stale_hosts_error_details,
                    )
                self._running = False
                return False

            # A copy left by a crash would undo hosts edits made since then
            hosts_file.cancel_hosts_cleanup_on_reboot()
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
            native_error: object = getattr(exc, 'winerror', None)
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
                        ProxyStartError.PORT_BIND_FAILED,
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
                    ProxyStartError.PORT_BIND_FAILED,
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
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - Any listener failure aborts startup
            log_buffer.log('Error', f'Failed to start proxy: {exc}')
            self._running = False
            return False
        return True

    async def _create_and_start_proxy_server(
        self,
        env_proxy_mode: bool,
        startup: _ProxyStartupState,
    ) -> _ProxyServerState | None:
        self._refresh_after_startup = False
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
        manual_http_proxy = upstream_setup.manual_http_proxy(self.settings)
        manual_socks5_proxy = upstream_setup.manual_socks5_proxy(self.settings)
        configured_upstream_mode = self.settings.upstream_transport_mode
        effective_upstream_mode = self._effective_upstream_mode()
        asset_connection_limit = self.settings.vpn_compat_max_assetdelivery_connections
        cdn_connection_limit = self.settings.vpn_compat_max_cdn_connections
        upstream_setup.log_upstream_transport_settings(
            configured_mode=configured_upstream_mode,
            effective_mode=effective_upstream_mode,
            system_proxy=system_http_proxy,
            manual_http_proxy=manual_http_proxy,
            manual_socks5_proxy=manual_socks5_proxy,
            asset_limit=asset_connection_limit,
            cdn_limit=cdn_connection_limit,
        )

        self._texture_stripper = TextureStripper(self.replacements)
        self._texture_stripper.set_cache_scraper(self.cache_scraper)
        self._apply_synthetic_cdn_default()
        scraper_ips = upstream_setup.endpoint_ip_candidates(real_endpoints)
        upstream_setup.set_cache_scraper_real_ips(self.cache_scraper, scraper_ips)
        scraper_http_proxy: HttpProxyConfig | None = None
        if effective_upstream_mode is UpstreamMode.SYSTEM_PROXY:
            scraper_http_proxy = system_http_proxy
        elif effective_upstream_mode is UpstreamMode.HTTP_CONNECT:
            scraper_http_proxy = manual_http_proxy
        elif effective_upstream_mode is UpstreamMode.AUTO:
            scraper_http_proxy = system_http_proxy or manual_http_proxy
        upstream_setup.set_cache_scraper_http_proxy_fallback(self.cache_scraper, scraper_http_proxy)

        with contextlib.suppress(Exception):
            json_viewer.AssetFetcher.set_scraper(self.cache_scraper)

        use_linux_helper = (not env_proxy_mode) and host_os.use_linux_privileged_helper()
        env_proxy_intercept_excluded_hosts: set[str] = set()
        if env_proxy_mode and host_os.IS_LINUX:
            env_proxy_intercept_excluded_hosts.update(self.linux_client.env_proxy_excluded_hosts())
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
                ProxyStartError.UPSTREAM_CONNECT_FAILED,
                {
                    'host': host,
                    'error': error,
                    'proxy_mode': ProxyMode.ENV if env_proxy_mode else ProxyMode.HOSTS,
                    'listen_port': listen_port,
                },
            )

        # Each listener starts with an empty Proxy tab log
        self.inspector.clear()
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
            splice_client_key=self.linux_client.key if host_os.IS_LINUX else None,
            intercept_hosts=active_hosts,
            intercept_all_hosts=self._env_proxy_intercept_all,
            intercept_excluded_hosts=env_proxy_intercept_excluded_hosts,
            auto_replace_rules=self.get_auto_replace_rules(),
            ca_cert_path=startup['ca_cert_path'],
            ca_key_path=startup['ca_key_path'],
            cert_cache_dir=startup['proxy_ca_dir'],
            vpn_compat_max_assetdelivery_connections=asset_connection_limit,
            vpn_compat_max_cdn_connections=cdn_connection_limit,
            custom_fflag_modifier=self.custom_fflag_modifier,
            on_upstream_connect_failure=on_upstream_connect_failure,
            upstream_endpoint_refresher=upstream_setup.refresh_real_upstream_endpoints,
            inspector=self.inspector,
        )
        self._proxy = proxy
        with self._lock:
            interceptors = list(self._module_interceptors)
        proxy.module_interceptors = interceptors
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

        if self._proxy is not None and self._proxy.tls_splice:
            # A listener asyncio closed after a broken accept fails the same probe
            await self._raise_selector_retry_for_proactor_tls_failure()

            # The splice listener never terminates TLS locally, so synthetic
            # certificate and loopback TLS fallbacks cannot repair this failure
            attempts = list(self._tls_startup_attempts)
            bbr2_stall = (
                host_os.IS_WINDOWS
                and any(attempt.get('handshake_timeout') for attempt in attempts)
                and await asyncio.to_thread(windows_tcp.confirmed_stall)
            )
            log_buffer.log(
                'Error',
                'Proxy startup aborted: TLS splice upstream transport probe failed',
            )
            self._emit_proxy_start_error(
                ProxyStartError.TLS_SELF_TEST_FAILED,
                {
                    'hosts': sorted(active_hosts),
                    'proxy_mode': ProxyMode.ENV if env_proxy_mode else ProxyMode.HOSTS,
                    'bbr2_stall': bbr2_stall,
                    'tls_attempts': attempts,
                    'error': 'TLS splice could not establish the upstream transport connection',
                },
            )
            await self._proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            self._running = False
            return False

        probe_host = min(active_hosts)
        tls_attempts = list(self._tls_startup_attempts)
        raw_tls_attempts: list[host_os.ErrorDetails] = []
        raw_probe_ok = False
        for attempt in tls_attempts:
            loopback_host = str(attempt.get('loopback') or '127.0.0.1')
            tls_max_name = str(attempt.get('tls_max') or PROXY_TLS_MAX_VERSION.name)
            tls_max_version = ssl.TLSVersion.__members__.get(tls_max_name, PROXY_TLS_MAX_VERSION)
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
            tls_max_version = ssl.TLSVersion.__members__.get(tls_max_name, PROXY_TLS_MAX_VERSION)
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
            ProxyStartError.TLS_SELF_TEST_FAILED,
            {
                'hosts': sorted(active_hosts),
                'proxy_mode': ProxyMode.ENV if env_proxy_mode else ProxyMode.HOSTS,
                'event_loop': type(self._loop).__name__,
                'python': platform.python_version(),
                'selector_fallback_attempted': self._loop_fallback.selector_attempted,
                'tls_attempts': tls_attempts,
                'raw_tls_attempts': raw_tls_attempts,
                'memory_tls_attempts': memory_tls_attempts,
                'in_memory_tls_ok': memory_probe_ok,
                'raw_tls_loopback_ok': raw_probe_ok,
            },
        )
        proxy = self._require_proxy()
        await proxy.stop()
        hosts_file.set_active_hosts_loopbacks(None)
        self._running = False
        return False

    async def _serve_env_proxy(
        self,
        startup: _ProxyStartupState,
        server: _ProxyServerState,
    ) -> None:
        proxy = self._require_proxy()
        active_hosts = server['active_hosts']
        listen_port = server['listen_port']
        env_proxy_intercept_excluded_hosts = server['env_proxy_intercept_excluded_hosts']
        hosts_file.set_active_hosts_loopbacks(None)
        if host_os.IS_LINUX and not self.linux_client.arm_env_proxy_override(
            self.roblox_env_proxy_url(), splice=self._use_splice_transport()
        ):
            log_buffer.log(
                'Error',
                'Linux Env Proxy startup aborted because the selected client override could not be armed',
            )
            self._emit_proxy_start_error(
                ProxyStartError.LINUX_ENV_PROXY_OVERRIDE_FAILED,
                {'client': startup['selected_linux_client_key'] or 'unknown'},
            )
            await proxy.stop()
            self._running = False
            return
        self._finish_startup(env_proxy_mode=True)
        if host_os.IS_LINUX and self.linux_client.native_keylog_armed:
            # The native Sober libcurl keylog permits the pinned bootstrap
            # ClientSettings response to be intercepted on its first fetch.
            self._set_linux_sober_clientsettings_passthrough(enabled=False)
            self.refresh_username_spoofer_interception()
            env_proxy_intercept_excluded_hosts -= CUSTOM_FFLAGS_INTERCEPT_HOSTS
        self._env_proxy_ready.set()
        self._apply_changes_made_during_startup()
        if env_proxy_intercept_excluded_hosts:
            client_name = (
                self.linux_client.installation.display_name
                if self.linux_client.installation is not None
                else 'Linux Roblox client'
            )
            log_buffer.log(
                'Proxy',
                f'{client_name} bootstrap hosts remain tunneled even when Proxy-tab '
                'intercept-all is enabled: '
                f'{", ".join(sorted(env_proxy_intercept_excluded_hosts))}',
            )
        self.inspector.clear()
        self.linux_client.start_clientsettings_timer(self._on_clientsettings_ready)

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
                target=texture_stripper.precheck.run,
                name='ReplacementPrecheck',
                daemon=True,
            )
            precheck_thread.start()

        try:
            await proxy.serve_forever()
        except asyncio.CancelledError:
            pass
        finally:
            self._env_proxy_ready.clear()
            self.linux_client.stop_clientsettings_timer()
            self._running = False

    async def _probe_relay(
        self, startup: _ProxyStartupState, server: _ProxyServerState
    ) -> tuple[bool, list[str]]:
        """Check that port 443 reaches the listener, where something relays it."""
        if self._use_splice_transport():
            return await self_tests.splice_connect_probe_result(
                set(server['active_hosts']), PROXY_PORT, explicit_proxy=False
            )
        if host_os.IS_MACOS or server['use_linux_helper']:
            return await self_tests.run_privileged_relay_tls_self_test(
                set(INTERCEPT_HOSTS), startup['ca_cert_path'], PROXY_PORT
            )
        return True, []

    def _install_hosts(
        self,
        active_hosts: set[str],
        error_details: host_os.ErrorDetails,
        *,
        use_linux_helper: bool,
    ) -> bool:
        """Send Roblox to the listener and arm the crash guards, unless stop() came first."""
        with self._lock:
            self._raise_if_stopping()
            if not use_linux_helper:
                if not hosts_file.add_hosts_entries(active_hosts, error_details=error_details):
                    return False
                dns.flush_dns()
            self._hosts_installed = True

            if not hosts_file.verify_hosts_entries(active_hosts, error_details=error_details):
                self._remove_hosts()
                return False

            with contextlib.suppress(OSError):
                processes.PROXY_OWNER_PID_FILE.write_text(str(os.getpid()))
            hosts_file.schedule_hosts_cleanup_on_reboot()
            hosts_watchdog.upsert_watchdog_task()
            self._heartbeat.start()
            return True

    def _remove_hosts(self) -> None:
        """Stop sending Roblox to the listener. The caller holds the lock."""
        # First, since each heartbeat arms the crash guard again
        self._heartbeat.stop()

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
                    'Could not remove Fleasion hosts entries; they may still redirect traffic: '
                    f'{cleanup_details.get("error") or "unknown cleanup failure"}',
                )
            # Clients would keep connecting to the cached loopback address
            dns.flush_dns()
        self._hosts_installed = False

        # Entries that are still there have to go at the next boot instead
        if hosts_cleaned:
            hosts_file.cancel_hosts_cleanup_on_reboot()
        with contextlib.suppress(OSError):
            processes.PROXY_OWNER_PID_FILE.unlink(missing_ok=True)

    async def _serve_hosts_proxy(
        self,
        startup: _ProxyStartupState,
        server: _ProxyServerState,
    ) -> None:
        proxy = self._require_proxy()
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
                if details.get('code') == ProxyStartError.LINUX_HOSTS_READ_ONLY:
                    self._emit_proxy_start_error(ProxyStartError.LINUX_HOSTS_READ_ONLY, details)
                else:
                    self._emit_proxy_start_error(ProxyStartError.LINUX_HELPER_UNAVAILABLE, details)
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

        try:
            relay_ok, relay_failures = await self._probe_relay(startup, server)
            self._finish_startup(env_proxy_mode=False)
        except asyncio.CancelledError:
            # The helper has already installed the hosts entries
            if use_linux_helper:
                linux_proxy_helper.stop_helper()
            raise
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
                self._emit_proxy_start_error(ProxyStartError.MACOS_RELAY_FAILED, relay_details)
            return

        hosts_error_details: host_os.ErrorDetails = {}
        try:
            hosts_installed = self._install_hosts(
                active_hosts, hosts_error_details, use_linux_helper=use_linux_helper
            )
        except asyncio.CancelledError:
            if use_linux_helper:
                linux_proxy_helper.stop_helper()
            raise
        if not hosts_installed:
            if hosts_error_details.get('notify_user'):
                self._emit_proxy_start_error(
                    _hosts_start_error(hosts_error_details), hosts_error_details
                )
            await proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            self._running = False
            return
        self.linux_client.start_clientsettings_timer(self._on_clientsettings_ready)
        self._hosts_proxy_ready.set()
        self._apply_changes_made_during_startup()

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
                target=texture_stripper.precheck.run,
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
            self._hosts_proxy_ready.clear()
            self.linux_client.stop_clientsettings_timer()
            with self._lock:
                if self._hosts_installed:
                    self._remove_hosts()
            with contextlib.suppress(Exception):
                await proxy.stop()
            hosts_file.set_active_hosts_loopbacks(None)
            self._running = False
            self._loop = None

    async def _run_proxy(self) -> None:
        with self._lock:
            # The Selector retry starts over, which a stop in between must prevent
            if self._stop_requested.is_set():
                return
            self._running = True
            loop = self._loop = asyncio.get_running_loop()
            self._startup_task = asyncio.current_task()
        env_proxy_mode = self._use_env_proxy_mode()
        try:
            await self._start_and_serve(loop, env_proxy_mode)
        except asyncio.CancelledError:
            if not self._stop_requested.is_set():
                raise
            await self._abandon_startup()
        finally:
            self._startup_task = None

    async def _start_and_serve(self, loop: asyncio.AbstractEventLoop, env_proxy_mode: bool) -> None:
        if host_os.IS_LINUX:
            self.linux_client.reselect()
        self._loop_fallback.install_diagnostics(
            loop, env_proxy_mode=env_proxy_mode, splice=self._use_splice_transport()
        )

        startup = self._prepare_proxy_startup(env_proxy_mode)
        if startup is None:
            return
        self._raise_if_stopping()

        if not env_proxy_mode:
            # Enable Sober's native key log before selecting routes and before
            # the privileged helper installs /etc/hosts. ClientSettings is then
            # part of the initially verified host set, avoiding a race between
            # proxy readiness and the helper's asynchronous route updates.
            self.linux_client.arm_hosts_sober_keylog(splice=self._use_splice_transport())

        server = await self._create_and_start_proxy_server(env_proxy_mode, startup)
        if server is None:
            return

        if not await self._verify_proxy_startup_tls(env_proxy_mode, startup, server):
            return

        if env_proxy_mode:
            await self._serve_env_proxy(startup, server)
            return
        await self._serve_hosts_proxy(startup, server)
