"""The asyncio proxy that intercepts Roblox traffic for Fleasion's features.

How the pieces fit:

- ``transport.connections`` accepts client connections in one of three modes:
  hosts-file TLS, explicit HTTP CONNECT, or TLS splice.
- ``session`` serves every decrypted HTTP/1 request through the features.
- ``transport.upstream_pool`` opens the verified connections to Roblox, using
  addresses resolved before the hosts file redirected them to loopback.
- ``inspection`` keeps the Proxy tab's request log and held traffic.

Untouched traffic is forwarded byte for byte, compression included. Only a
body a feature rewrites is decoded, and it is then sent plain with a fresh
Content-Length, which Roblox accepts for both requests and responses.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from .asset_trace import AssetTrace
from .client_settings_cache import ClientSettingsLocalCache
from .client_settings_long_poll import CLIENT_SETTINGS_MAX_HOLD_SECONDS
from .errors import best_effort_log
from .h2_transport import H2FeatureBridge
from .http.message import host_header, parse_status_code
from .http.reader import parse_message, read_head, send_and_read_response
from .inspection.preview import PREVIEW_CAPTURE_CAP
from .inspection.traffic import TrafficInspector
from .roblox_hosts import GAMEJOIN_HOST, INTERCEPT_HOSTS, MODULE_API_HOSTS
from .session.session import HttpSession
from .transport.connections import ConnectionHandler
from .transport.splice_state import SpliceState
from .transport.tls import CertificateAuthority, LocalTlsContexts
from .transport.upstream_pool import UpstreamPool, UpstreamSettings
from .upstream import UpstreamMode, normalize_upstream_mode

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from concurrent.futures import Executor
    from pathlib import Path

    from fleasion.utils.linux_client_keys import LinuxClientKey

    from .addons.cache_scraper import CacheScraper
    from .addons.custom_fflags import CustomFFlagModifier
    from .addons.texture_stripper import TextureStripper
    from .http.message import HttpHead
    from .types import (
        AutoReplaceRule as AutoReplaceRule,
        ModuleInterceptor as _ModuleInterceptor,
        ProxyRequestLogEntry as ProxyRequestLogEntry,
    )
    from .upstream import (
        HttpProxyConfig,
        Socks5ProxyConfig,
        UpstreamConnectResult,
        UpstreamEndpoint,
    )

log = logging.getLogger(__name__)

# A join followed by no asset traffic for this long suggests assets bypass the proxy
ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS = 20.0

_LISTEN_BACKLOG = 256
_FIRST_REQUEST_TIMEOUT = 15.0
_HTTP2_PREFACE = b'PRI * HTTP/2.0'


def _normalized_hosts(hosts: Iterable[str]) -> frozenset[str]:
    return frozenset(str(host).strip().lower().rstrip('.') for host in hosts if str(host).strip())


class FleasionProxy:
    """Intercepts Roblox traffic and applies Fleasion's features to it.

    The proxy owns the shared state every connection uses: the feature
    add-ons, the Proxy tab inspector, the upstream pool, and the TLS
    contexts. Settings changed from the GUI apply from the next request on.
    """

    def __init__(  # ruff: ignore[too-many-positional-arguments]
        self,
        texture_stripper: TextureStripper,
        cache_scraper: CacheScraper,
        host_certs: dict[str, tuple[Path, Path]],
        upstream_endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]] | None = None,
        default_cert: tuple[Path, Path] | None = None,
        port: int = 443,
        max_workers: int = 8,
        upstream_ips: dict[str, list[str]] | None = None,
        upstream_mode: str | UpstreamMode = UpstreamMode.AUTO,
        system_http_proxy: HttpProxyConfig | None = None,
        manual_http_proxy: HttpProxyConfig | None = None,
        manual_socks5_proxy: Socks5ProxyConfig | None = None,
        wire_preserving_passthrough: bool = False,
        explicit_proxy: bool = False,
        intercept_hosts: Iterable[str] | None = None,
        vpn_compat_max_assetdelivery_connections: int = 16,
        vpn_compat_max_cdn_connections: int = 32,
        custom_fflag_modifier: CustomFFlagModifier | None = None,
        on_upstream_connect_failure: Callable[[str, str], None] | None = None,
        upstream_endpoint_refresher: Callable[[str], Sequence[UpstreamEndpoint | str]]
        | None = None,
        ca_cert_path: Path | None = None,
        ca_key_path: Path | None = None,
        cert_cache_dir: Path | None = None,
        intercept_all_hosts: bool = False,
        intercept_excluded_hosts: Iterable[str] | None = None,
        auto_replace_rules: Iterable[AutoReplaceRule] | None = None,
        tls_splice: bool = False,
        splice_client_key: LinuxClientKey | None = None,
    ) -> None:
        if default_cert is None and not tls_splice:
            msg = 'default_cert is required'
            raise ValueError(msg)

        # Feature add-ons and their settings
        self.texture_stripper = texture_stripper
        self.cache_scraper = cache_scraper
        self.custom_fflag_modifier = custom_fflag_modifier
        self._module_interceptors: list[_ModuleInterceptor] = []
        self._auto_replace_rules: list[AutoReplaceRule] = list(auto_replace_rules or ())
        self._asset_trace = AssetTrace()
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix='fleasion-cpu'
        )

        # Which hosts are decrypted, and how untouched traffic is forwarded
        self._intercept_hosts = (
            frozenset(intercept_hosts) if intercept_hosts is not None else INTERCEPT_HOSTS
        )
        self._intercept_all_hosts = bool(intercept_all_hosts)
        self._intercept_excluded_hosts = _normalized_hosts(intercept_excluded_hosts or ())
        self._wire_preserving_passthrough = bool(wire_preserving_passthrough)

        # Custom FastFlags caches shared by every session
        self._client_settings_dictionary_cache: dict[str, bytes] = {}
        self._client_settings_local_cache: ClientSettingsLocalCache | None = (
            ClientSettingsLocalCache()
        )
        self._client_settings_max_hold_seconds = CLIENT_SETTINGS_MAX_HOLD_SECONDS

        # Asset batches wake CDN requests waiting for their routes through this event
        self._batch_routes_event = asyncio.Event()

        # Components
        self.inspector = TrafficInspector()
        self.upstreams = UpstreamPool(
            upstream_endpoints if upstream_endpoints is not None else upstream_ips or {},
            UpstreamSettings(
                mode=normalize_upstream_mode(upstream_mode),
                system_http_proxy=system_http_proxy,
                manual_http_proxy=manual_http_proxy,
                manual_socks5_proxy=manual_socks5_proxy,
                max_api_connections=int(vpn_compat_max_assetdelivery_connections or 16),
                max_cdn_connections=int(vpn_compat_max_cdn_connections or 32),
            ),
            refresher=upstream_endpoint_refresher,
            on_refreshed=self._share_refreshed_endpoints,
            on_failure=on_upstream_connect_failure,
        )
        authority = (
            CertificateAuthority(ca_cert_path, ca_key_path, cert_cache_dir)
            if ca_cert_path is not None and ca_key_path is not None and cert_cache_dir is not None
            else None
        )
        self.tls = LocalTlsContexts(host_certs, default_cert, self, authority)
        self.splice = SpliceState(enabled=tls_splice, client_key=splice_client_key)
        self.connections = ConnectionHandler(self, explicit=explicit_proxy, splice=tls_splice)

        # Listeners
        self.port = port
        self._explicit_proxy = bool(explicit_proxy)
        self._tls_splice = bool(tls_splice)
        self._server: asyncio.Server | None = None
        self._servers: list[asyncio.Server] = []
        self._listening_loopbacks: set[str] = set()

        # Traffic diagnostics
        self._last_gamejoin_time = 0.0
        self._last_asset_traffic_time = 0.0
        self._asset_diag_generation = 0
        self._asset_diag_tasks: set[asyncio.Task[None]] = set()

    #
    # Listening
    #

    async def start(self) -> None:
        """Listen on IPv4 loopback, and on IPv6 loopback when the system allows it."""
        listener_tls = None if self._explicit_proxy or self._tls_splice else self.tls.default
        if self._explicit_proxy:
            mode = 'HTTP CONNECT'
        else:
            mode = 'TLS splice' if self._tls_splice else 'TLS'

        self._server = await asyncio.start_server(
            self.connections.handle,
            host='127.0.0.1',
            port=self.port,
            ssl=listener_tls,
            backlog=_LISTEN_BACKLOG,
            reuse_address=True,
        )

        # Port 0 asks for any free port, which the IPv6 listener then shares
        self.port = int(self._server.sockets[0].getsockname()[1])
        self._servers = [self._server]
        self._listening_loopbacks = {'127.0.0.1'}
        log.info('Fleasion proxy listening on 127.0.0.1:%d (%s)', self.port, mode)

        try:
            ipv6_server = await asyncio.start_server(
                self.connections.handle,
                host='::1',
                port=self.port,
                ssl=listener_tls,
                backlog=_LISTEN_BACKLOG,
                reuse_address=True,
            )
        except OSError as exc:
            best_effort_log(
                'Proxy', f'IPv6 loopback listener unavailable on [::1]:{self.port}: {exc}'
            )
            return
        self._servers.append(ipv6_server)
        self._listening_loopbacks.add('::1')
        log.info('Fleasion proxy listening on [::1]:%d (%s)', self.port, mode)

    async def serve_forever(self) -> None:
        if not self._servers:
            return
        await asyncio.gather(*(server.serve_forever() for server in self._servers))

    async def stop(self) -> None:
        """Close the listeners and every open connection."""
        if self._client_settings_local_cache is not None:
            self._client_settings_local_cache.clear()

        # Held traffic would otherwise keep its coroutine and executor thread parked
        self.inspector.drop_all()

        # Spliced connections run their own tasks, which are cancelled outright
        self.splice.clear()
        splice_tasks = list(self.splice.tasks)
        for task in splice_tasks:
            task.cancel()
        await asyncio.gather(*splice_tasks, return_exceptions=True)

        servers = list(self._servers)
        if self._server is not None and self._server not in servers:
            servers.append(self._server)
        for server in servers:
            server.close()
        for server in servers:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), timeout=3.0)
        self._servers = []
        self._server = None
        self._listening_loopbacks = set()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def loopback_ips_for_hosts(self) -> tuple[str, ...]:
        """The loopback addresses actually listened on, IPv4 first."""
        ordered = [ip for ip in ('127.0.0.1', '::1') if ip in self._listening_loopbacks]
        return tuple(ordered) or ('127.0.0.1',)

    def set_local_tls_max_version(self, version: ssl.TLSVersion) -> None:
        """Update the TLS ceiling of the client-facing contexts.

        Local interception is normally capped at TLS 1.2 for Windows
        compatibility. Startup diagnostics may relax that ceiling when a
        machine cannot complete the capped loopback handshake.
        """
        self.tls.set_max_version(version)

    #
    # Settings
    #

    def set_module_interceptors(self, interceptors: Iterable[_ModuleInterceptor]) -> None:
        """Set the interceptors that see game joins and profile API calls."""
        self._module_interceptors = list(interceptors)

    def set_auto_replace_rules(self, rules: Iterable[AutoReplaceRule]) -> None:
        """Replace the live Auto Replace rules."""
        self._auto_replace_rules = list(rules or ())

    def set_intercept_hosts(self, hosts: Iterable[str]) -> None:
        """Update the feature hosts decrypted in explicit-proxy mode."""
        self._intercept_hosts = frozenset(hosts)

    def set_intercept_all_hosts(self, enabled: bool) -> None:
        """Decrypt and log hosts outside Fleasion's own features too.

        The feature hosts work either way. This only widens what else the
        Proxy tab can see and hold.
        """
        self._intercept_all_hosts = bool(enabled)

    def set_intercept_excluded_hosts(self, hosts: Iterable[str]) -> None:
        """Update the hosts that must stay undecrypted tunnels in explicit-proxy mode."""
        self._intercept_excluded_hosts = _normalized_hosts(hosts)

    @property
    def tls_splice(self) -> bool:
        """Whether TLS is spliced to the client's own keys instead of re-encrypted."""
        return self._tls_splice

    @property
    def intercept_hosts(self) -> frozenset[str]:
        """Fleasion's own feature hosts, decrypted whatever the Proxy tab says."""
        return self._intercept_hosts

    def is_excluded(self, host: str) -> bool:
        """Whether *host* must stay an undecrypted tunnel."""
        return host in self._intercept_excluded_hosts

    def should_intercept(self, host: str, port: int) -> bool:
        """Whether an explicit-proxy CONNECT to *host* should be decrypted."""
        host = (host or '').strip().lower().rstrip('.')
        return (
            port == 443
            and host not in self._intercept_excluded_hosts
            and (self._intercept_all_hosts or host in self._intercept_hosts)
        )

    def _share_refreshed_endpoints(self, host: str, ips: list[str]) -> None:
        """Point the cache scraper's API bypass at a host's refreshed IPs."""
        self.cache_scraper.update_real_ips({host: ips})

    #
    # TLS splice
    #

    def switch_splice_linux_client(self, client_key: LinuxClientKey) -> bool:
        """Read splice keys from another Linux client without restarting the listener."""
        return self.splice.switch_client(client_key)

    def mark_splice_decrypted(self, host: str) -> bool:
        """Record verified decrypted traffic, which also proves the Sober session."""
        return self.splice.mark_decrypted(host)

    def verified_sober_session_identity(self) -> tuple[str, str] | None:
        """Return only a Sober scope observed during real decrypted traffic."""
        return self.splice.verified_sober_identity

    #
    # Sessions
    #

    async def run_http_session(
        self,
        first_request: HttpHead,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        *,
        upstream: UpstreamConnectResult | None = None,
    ) -> None:
        """Serve every request of one decrypted HTTP/1 connection."""
        session = HttpSession(self, host, reader, writer, upstream=upstream)
        await session.run(first_request)

    async def serve_spliced_session(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        upstream: UpstreamConnectResult,
    ) -> None:
        """Serve a spliced TLS stream with the HTTP/1 or HTTP/2 engine it negotiated."""
        first = await asyncio.wait_for(read_head(reader), timeout=_FIRST_REQUEST_TIMEOUT)
        if first is None:
            return
        if first.first_line == _HTTP2_PREFACE:
            await self.serve_decrypted_h2_session(
                reader, writer, host, upstream, initial_client_data=first.wire
            )
            return
        if b' HTTP/1.' not in first.first_line:
            msg = 'The negotiated splice application protocol is not HTTP/1.1'
            raise ValueError(msg)
        await self.run_http_session(first, reader, writer, host, upstream=upstream)

    async def serve_decrypted_http_session(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        upstream: UpstreamConnectResult,
    ) -> None:
        """Run the HTTP/1 features on streams another layer already decrypted.

        The caller owns TLS authentication and decryption. The supplied
        upstream is never replaced if it becomes unusable.
        """
        host = host.strip().lower().rstrip('.')
        if not self.should_intercept(host, 443):
            msg = 'Host is not enabled for HTTP interception'
            raise ValueError(msg)
        if upstream.reader is None or upstream.writer is None:
            msg = 'Authenticated upstream streams are required'
            raise ValueError(msg)

        first = await asyncio.wait_for(read_head(reader), timeout=_FIRST_REQUEST_TIMEOUT)
        if first is None:
            return
        if b' HTTP/1.' not in first.first_line:
            msg = 'Only HTTP/1.x is supported by this stream adapter'
            raise ValueError(msg)
        if host_header(first.headers) != host:
            msg = 'Request Host does not match authenticated session host'
            raise ValueError(msg)
        await self.run_http_session(first, reader, writer, host, upstream=upstream)

    async def serve_decrypted_h2_session(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        upstream: UpstreamConnectResult,
        *,
        initial_client_data: bytes = b'',
    ) -> None:
        """Run the features on authenticated HTTP/2 streams.

        The caller must verify both TLS peers and negotiate HTTP/2 first.
        """
        host = host.strip().lower().rstrip('.')
        if not self.should_intercept(host, 443):
            msg = 'Host is not enabled for HTTP interception'
            raise ValueError(msg)
        bridge = H2FeatureBridge(self, host, reader, writer, upstream)
        await bridge.run(initial_client_data=initial_client_data)

    def may_stream_untouched_cdn(self) -> bool:
        """Whether no feature needs to inspect CDN response bodies."""
        return not (
            self.cache_scraper.enabled
            or self._auto_replace_rules
            or self._intercept_all_hosts
            or self._asset_trace.enabled
        )

    def batch_route_change_event(self) -> asyncio.Event:
        """Return the event the next completed asset batch sets."""
        return self._batch_routes_event

    def signal_batch_route_change(self) -> None:
        """Wake CDN requests waiting for a completed asset batch."""
        event = self._batch_routes_event
        self._batch_routes_event = asyncio.Event()
        event.set()

    #
    # Proxy tab
    #

    async def replay_request(
        self, entry_id: int, raw_request: bytes, host: str
    ) -> ProxyRequestLogEntry | None:
        """Resend a captured or edited request, updating its existing row in place.

        Must run on the proxy's own event loop, through ``run_coroutine_threadsafe``,
        since it shares upstream connection limits with live traffic.
        """
        entry = self.inspector.find(entry_id)
        if entry is None:
            return None
        parsed = await parse_message(raw_request)
        if parsed is None:
            entry['response_raw'] = b'<replay failed: could not parse the request>'
            return entry

        # The row now describes the replayed request
        head, body = parsed
        parts = head.first_line.split(b' ', 2)
        if parts:
            entry['method'] = parts[0].decode('ascii', errors='replace')
        if len(parts) > 1:
            entry['path'] = parts[1].decode('ascii', errors='replace')
        entry['request_raw'] = raw_request[:PREVIEW_CAPTURE_CAP]
        entry['status'] = None
        entry['size'] = 0
        entry['ms'] = None

        await self._replay_upstream(entry, host, head.wire + body.wire)
        return entry

    async def _replay_upstream(
        self, entry: ProxyRequestLogEntry, host: str, request: bytes
    ) -> None:
        """Send *request* on a fresh connection and record the response on *entry*."""
        started = time.time()
        try:
            connection = await self.connect_upstream(host)
        except (OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
            entry['response_raw'] = f'<replay error: {exc}>'.encode()
            return
        if connection.writer is None or connection.reader is None:
            error = connection.error or 'no upstream reachable'
            entry['response_raw'] = f'<replay failed: {error}>'.encode()
            return

        try:
            response = await send_and_read_response(connection.reader, connection.writer, request)
        except (OSError, RuntimeError, TimeoutError, asyncio.IncompleteReadError) as exc:
            entry['response_raw'] = f'<replay error: {exc}>'.encode()
            return
        finally:
            with contextlib.suppress(Exception):
                connection.writer.close()

        if response is None:
            entry['response_raw'] = b'<replay: upstream sent no response>'
            return
        response_head, response_body = response
        full_response = response_head.wire + response_body.wire
        entry['response_raw'] = full_response[:PREVIEW_CAPTURE_CAP]
        entry['size'] = len(full_response)
        entry['status'] = parse_status_code(response_head.first_line)
        entry['ms'] = round((time.time() - started) * 1000)

    #
    # Session host
    #

    @property
    def asset_trace(self) -> AssetTrace:
        return self._asset_trace

    @property
    def module_interceptors(self) -> Sequence[_ModuleInterceptor]:
        return self._module_interceptors

    @property
    def auto_replace_rules(self) -> Sequence[AutoReplaceRule]:
        return self._auto_replace_rules

    @property
    def intercept_all_hosts(self) -> bool:
        return self._intercept_all_hosts

    @property
    def executor(self) -> Executor | None:
        return self._executor

    @property
    def client_settings_cache(self) -> ClientSettingsLocalCache | None:
        return self._client_settings_local_cache

    @property
    def client_settings_dictionaries(self) -> dict[str, bytes]:
        return self._client_settings_dictionary_cache

    @property
    def client_settings_max_hold_seconds(self) -> float:
        return self._client_settings_max_hold_seconds

    async def connect_upstream(self, host: str) -> UpstreamConnectResult:
        return await self.upstreams.connect(host)

    def preserve_unmodified_wire(self, host: str) -> bool:
        """Whether untouched traffic for *host* must keep its exact wire form.

        Browser calls to the profile and thumbnail APIs can depend on repeated
        headers, which re-framing from the parsed map would collapse into a
        CORS failure. Join traffic may carry duplicate or signed headers. The
        spoofers still rewrite their own endpoints either way.
        """
        return (
            self._wire_preserving_passthrough or host == GAMEJOIN_HOST or host in MODULE_API_HOSTS
        )

    def note_upstream_fallback(self, host: str, result: UpstreamConnectResult) -> None:
        self.upstreams.note_fallback(host, result)

    def report_upstream_failure(self, host: str, error: str) -> None:
        self.upstreams.report_failure(host, error)

    #
    # Traffic diagnostics
    #

    def note_asset_traffic(self) -> None:
        self._last_asset_traffic_time = time.monotonic()

    def note_gamejoin_traffic(self) -> None:
        """Start watching for the asset traffic that should follow a join."""
        self._last_gamejoin_time = time.monotonic()
        self._asset_diag_generation += 1
        task = asyncio.create_task(
            self._warn_if_asset_traffic_missing(
                self._asset_diag_generation, self._last_gamejoin_time
            )
        )
        self._asset_diag_tasks.add(task)
        task.add_done_callback(self._asset_diag_tasks.discard)

    async def _warn_if_asset_traffic_missing(self, generation: int, gamejoin_time: float) -> None:
        await asyncio.sleep(ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS)

        # A later join restarts the watch, and any asset request ends it
        if generation != self._asset_diag_generation:
            return
        if self._last_asset_traffic_time >= gamejoin_time:
            return
        best_effort_log(
            'ProxyDiag',
            'Game join traffic was intercepted, but no assetdelivery/CDN requests reached Fleasion '
            f'within {ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS:.0f}s. '
            'Possible asset traffic bypass: IPv6 loopback, stale DNS cache, hosts-file protection, '
            'or security/VPN filtering.',
        )
