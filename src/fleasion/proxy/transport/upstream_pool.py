"""Connections from the proxy to the real Roblox servers."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fleasion.proxy.errors import best_effort_log, run_isolated
from fleasion.proxy.roblox_hosts import ASSET_DELIVERY_HOST, PROFILE_API_HOST, THUMBNAILS_API_HOST
from fleasion.proxy.transport.upstream import (
    AutoConnector,
    DirectIpConnector,
    HttpConnectConnector,
    Socks5Connector,
    UnavailableConnector,
    UpstreamEndpoint,
    UpstreamMode,
    normalize_endpoints,
)
from fleasion.utils import log_buffer

from .tls import upstream_context

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from fleasion.proxy.transport.upstream import (
        BaseUpstreamConnector,
        HttpProxyConfig,
        Socks5ProxyConfig,
        UpstreamConnectResult,
    )

    type EndpointRefresher = Callable[[str], Sequence[UpstreamEndpoint | str]]

# A burst of client retries refreshes DNS at most this often per host
ENDPOINT_REFRESH_COOLDOWN_SECONDS = 5.0

QUICK_ATTEMPTS = 2
"""How many connections to the known addresses are tried before refreshing DNS."""

QUICK_ATTEMPT_TIMEOUT = 3.0
"""How long each of those waits for an answer.

Some routes to Roblox drop every packet from certain local ports, so waiting
longer on one connection cannot help, while a new one gets a new port.
"""

# Startup probes use a short timeout and a few addresses per host
_PROBE_TIMEOUT = 3.0
_PROBE_TARGETS = 3


@dataclass(frozen=True, slots=True)
class UpstreamSettings:
    """How the proxy reaches Roblox, from the user's network settings.

    Attributes
    ----------
    mode : UpstreamMode
        Direct IPs, a proxy, or ``AUTO`` to fall back between them.
    system_http_proxy, manual_http_proxy, manual_socks5_proxy
        The proxies available as transports, if any.
    max_api_connections, max_cdn_connections : int
        Concurrent connection caps per host, for VPNs that drop bursts.
    """

    mode: UpstreamMode = UpstreamMode.AUTO
    system_http_proxy: HttpProxyConfig | None = None
    manual_http_proxy: HttpProxyConfig | None = None
    manual_socks5_proxy: Socks5ProxyConfig | None = None
    max_api_connections: int = 16
    max_cdn_connections: int = 32


def _describe_attempts(failures: Sequence[UpstreamConnectResult]) -> str:
    return ' | '.join(
        f'attempt {number}: {failure.error or "failed"}'
        for number, failure in enumerate(failures, 1)
    )


class UpstreamPool:
    """Opens connections to Roblox through the configured transport.

    Intercepted hosts resolve to loopback while Fleasion runs, so connections
    use endpoints resolved beforehand. When the only transport is direct IPs,
    a failed connection is replaced by a new one to the same endpoints. If that
    fails too, the endpoints are refreshed for a last attempt.

    Parameters
    ----------
    endpoints : Mapping[str, Sequence[UpstreamEndpoint | str]]
        The real addresses of each host.
    settings : UpstreamSettings
        The transport configuration.
    refresher : EndpointRefresher | None
        Resolves fresh endpoints for a host, bypassing the hosts file.
    on_refreshed : Callable[[str, list[str]], None] | None
        Told the new IPs of a refreshed host.
    on_failure : Callable[[str, str], None] | None
        Told about the first connection the system denied, to warn the user once.
    """

    def __init__(
        self,
        endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]],
        settings: UpstreamSettings,
        *,
        refresher: EndpointRefresher | None = None,
        on_refreshed: Callable[[str, list[str]], None] | None = None,
        on_failure: Callable[[str, str], None] | None = None,
    ) -> None:
        self._endpoints = normalize_endpoints(endpoints)
        self._resolved_endpoints = dict(self._endpoints)
        self._refresher = refresher
        self._on_refreshed = on_refreshed
        self._on_failure = on_failure
        self._failure_reported = False
        self._fallbacks_reported: set[tuple[str, str]] = set()
        self._last_refresh: dict[str, float] = {}
        self._refresh_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.ssl_context: ssl.SSLContext | None = upstream_context()

        # Per-host caps keep VPN tunnels from seeing connection bursts
        api_limit = max(1, settings.max_api_connections or 16)
        cdn_limit = max(1, settings.max_cdn_connections or 32)
        self._host_limits = {
            ASSET_DELIVERY_HOST: asyncio.Semaphore(api_limit),
            PROFILE_API_HOST: asyncio.Semaphore(api_limit),
            THUMBNAILS_API_HOST: asyncio.Semaphore(api_limit),
            'clientsettingscdn.roblox.com': asyncio.Semaphore(api_limit),
            'clientsettings.roblox.com': asyncio.Semaphore(api_limit),
            'contentdelivery.roblox.com': asyncio.Semaphore(api_limit),
            'fts.rbxcdn.com': asyncio.Semaphore(cdn_limit),
        }

        # Every transport, and the one chosen by the mode
        self.mode = settings.mode
        self.direct: BaseUpstreamConnector = DirectIpConnector()
        self.system_http: BaseUpstreamConnector | None = (
            HttpConnectConnector(settings.system_http_proxy, method='system_http_connect')
            if settings.system_http_proxy is not None
            else None
        )
        self.manual_http: BaseUpstreamConnector | None = (
            HttpConnectConnector(settings.manual_http_proxy)
            if settings.manual_http_proxy is not None
            else None
        )
        self.manual_socks5: BaseUpstreamConnector | None = (
            Socks5Connector(settings.manual_socks5_proxy)
            if settings.manual_socks5_proxy is not None
            else None
        )
        self.connector = self._select_connector()

    @property
    def host_limits(self) -> Mapping[str, asyncio.Semaphore]:
        """The concurrency cap of each capped host."""
        return self._host_limits

    def _select_connector(self) -> BaseUpstreamConnector:
        match self.mode:
            case UpstreamMode.DIRECT_IP:
                return self.direct
            case UpstreamMode.SYSTEM_PROXY:
                return self.system_http or UnavailableConnector(
                    'system_http_connect', 'no system HTTP proxy detected'
                )
            case UpstreamMode.HTTP_CONNECT:
                return self.manual_http or UnavailableConnector(
                    UpstreamMode.HTTP_CONNECT.value, 'manual HTTP CONNECT proxy is not configured'
                )
            case UpstreamMode.SOCKS5:
                return self.manual_socks5 or UnavailableConnector(
                    UpstreamMode.SOCKS5.value, 'manual SOCKS5 proxy is not configured'
                )
            case _:
                return AutoConnector(
                    direct=self.direct,
                    system_http_proxy=self.system_http,
                    manual_http_proxy=self.manual_http,
                    manual_socks5=self.manual_socks5,
                )

    #
    # Endpoints
    #

    def set_endpoints(self, endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]]) -> None:
        self._endpoints = normalize_endpoints(endpoints)
        self._resolved_endpoints = dict(self._endpoints)

    def endpoints_for_hosts(self, hosts: Iterable[str]) -> dict[str, list[UpstreamEndpoint]]:
        """Return a copy of the resolved routes for *hosts*.

        These hosts cannot be resolved again through the OS while they point
        at loopback, so keeping their routes lets optional intercepts be added
        without falling back to public DNS.
        """
        return {host: list(self._endpoints[host]) for host in hosts if host in self._endpoints}

    def endpoints_for(self, host: str, max_targets: int | None = None) -> list[UpstreamEndpoint]:
        endpoints = self._endpoints.get(host, []) or [UpstreamEndpoint(host=host)]
        return endpoints[:max_targets] if max_targets is not None else endpoints

    def known_hosts(self) -> list[str]:
        return sorted(self._endpoints)

    #
    # Connecting
    #

    async def connect(
        self,
        host: str,
        *,
        timeout: float = 10.0,
        tls: bool = True,
    ) -> UpstreamConnectResult:
        """Open a connection to *host*, within its concurrency cap.

        The connection is verified TLS, or plain TCP without *tls*, for a
        splice that relays the client's own TLS.
        """
        ssl_ctx = self.ssl_context if tls else None
        async with self._host_limits.get(host, contextlib.nullcontext()):
            if self._direct_only():
                return await self._connect_with_recovery(host, ssl_ctx, timeout)
            return await self.connector.connect(host, self.endpoints_for(host), ssl_ctx, timeout)

    def _direct_only(self) -> bool:
        """Whether a failed connection has no transport to fall back to."""
        if self.mode == UpstreamMode.DIRECT_IP:
            return True
        return self.mode == UpstreamMode.AUTO and not (
            self.system_http or self.manual_http or self.manual_socks5
        )

    async def _connect_with_recovery(
        self, host: str, ssl_ctx: ssl.SSLContext | None, timeout: float
    ) -> UpstreamConnectResult:
        """Try new connections until one works, the last after refreshing DNS."""
        quick_timeout = min(timeout, QUICK_ATTEMPT_TIMEOUT)
        failures: list[UpstreamConnectResult] = []

        # A dropped connection says nothing about the address, so keep using it
        for _ in range(QUICK_ATTEMPTS):
            result = await self._attempt(host, ssl_ctx, quick_timeout, failures)
            if result.writer is not None:
                return result

        # Roblox may have moved the host, so look for new addresses before the last attempt
        await self._refresh_endpoints(host)
        result = await self._attempt(host, ssl_ctx, timeout, failures)
        if result.writer is not None:
            return result

        result.error = _describe_attempts(failures)
        result.access_denied = any(failure.access_denied for failure in failures)
        return result

    async def _attempt(
        self,
        host: str,
        ssl_ctx: ssl.SSLContext | None,
        timeout: float,
        failures: list[UpstreamConnectResult],
    ) -> UpstreamConnectResult:
        """Open one new connection, adding it to *failures* if it does not work."""
        result = await self.connector.connect(host, self.endpoints_for(host), ssl_ctx, timeout)
        if result.writer is None:
            failures.append(result)
        else:
            self._note_connected(host, result, failures)
        return result

    def _note_connected(
        self, host: str, result: UpstreamConnectResult, failures: Sequence[UpstreamConnectResult]
    ) -> None:
        """Remember which address works, and log a connection that needed retries."""
        if host in self._last_refresh:
            self._prefer_endpoint(host, result.endpoint)
        if not failures:
            return

        if isinstance(self.connector, AutoConnector):
            self.connector.note_direct_success(host)
        log_buffer.log(
            'Proxy',
            f'Upstream recovered for {host} on a new connection via {result.endpoint}; '
            f'failed before: {_describe_attempts(failures)}',
        )

    def _prefer_endpoint(self, host: str, address: str) -> None:
        """Try *address* first from now on, so a dead one does not slow every connection."""
        endpoints = self._endpoints.get(host)
        if not endpoints:
            return
        self._endpoints[host] = sorted(endpoints, key=lambda endpoint: endpoint.address != address)

    async def _refresh_endpoints(self, host: str) -> None:
        """Resolve fresh endpoints for *host*, at most once per cooldown.

        Connections that fail together wait for the same refresh. The cooldown
        starts when it ends, so a slow one is not repeated by those waiting.
        """
        refresher = self._refresher
        if refresher is None:
            return
        async with self._refresh_locks[host]:
            elapsed = time.monotonic() - self._last_refresh.get(host, 0.0)
            if elapsed < ENDPOINT_REFRESH_COOLDOWN_SECONDS:
                return
            await self._resolve_endpoints(host, refresher)
            self._last_refresh[host] = time.monotonic()

    async def _resolve_endpoints(self, host: str, refresher: EndpointRefresher) -> None:
        """Put fresh endpoints of *host* ahead of the ones it was set up with.

        The refresh can only ask public DNS while the hosts file is in use, and
        its answers may not be reachable through a VPN. The original endpoints
        came from the system resolver, so they are never dropped.
        """
        try:
            raw = await asyncio.to_thread(refresher, host)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - The refresher is a pluggable callback
            log_buffer.log('Proxy', f'Runtime endpoint refresh failed for {host}: {exc}')
            return
        refreshed = normalize_endpoints({host: raw}).get(host, [])
        if not refreshed:
            return

        previous = self._endpoints.get(host, [])
        original = self._resolved_endpoints.get(host, [])
        self._endpoints[host] = list(dict.fromkeys((*refreshed, *original)))

        ips = [endpoint.ip for endpoint in refreshed if endpoint.ip]
        callback = self._on_refreshed
        if callback is not None and ips:
            run_isolated(
                lambda: callback(host, ips),
                lambda exc: log_buffer.log(
                    'Cache', f'Could not refresh API bypass endpoints for {host}: {exc}'
                ),
            )

        old_ips = ', '.join(endpoint.address for endpoint in previous)
        new_ips = ', '.join(endpoint.address for endpoint in self._endpoints[host])
        log_buffer.log(
            'Proxy', f'Refreshed upstream endpoints for {host}: {old_ips or "none"} -> {new_ips}'
        )

    #
    # Diagnostics
    #

    def note_fallback(self, host: str, result: UpstreamConnectResult) -> None:
        """Log once per host and transport when a connection fell back from direct IPs."""
        if result.method == UpstreamMode.DIRECT_IP.value or not result.prior_errors:
            return
        key = (host, result.method)
        if key in self._fallbacks_reported:
            return
        self._fallbacks_reported.add(key)
        log_buffer.log(
            'Proxy',
            f'Upstream direct_ip failed for {host}; using {result.method} via {result.endpoint}',
        )

    def report_failure(self, host: str, result: UpstreamConnectResult) -> None:
        """Warn the user, once, that the system is blocking Fleasion.

        A timeout, reset or DNS failure says nothing about a firewall, and
        Roblox retries on its own, so only a denied socket is worth a warning.
        """
        callback = self._on_failure
        if not result.access_denied or self._failure_reported or callback is None:
            return
        self._failure_reported = True
        run_isolated(
            lambda: callback(host, result.error or 'access denied'),
            lambda exc: best_effort_log(
                'Proxy', f'Failed to report upstream connection failure: {exc}'
            ),
        )

    async def self_test(self, hosts: set[str] | None = None) -> None:
        """Probe every transport for each host and log which ones work.

        Hosts often share edge IPs, so they are probed one at a time to avoid
        looking like a connection flood to fragile router protection.
        """
        transports = [
            connector
            for connector in (self.direct, self.system_http, self.manual_http, self.manual_socks5)
            if connector is not None
        ]
        for host in sorted(hosts or self._endpoints):
            await self._probe(host, transports)

    async def _probe(self, host: str, transports: list[BaseUpstreamConnector]) -> None:
        endpoints = self.endpoints_for(host, _PROBE_TARGETS)
        first_working: str | None = None
        direct_failed = False
        for connector in transports:
            result = await connector.connect(
                host, endpoints, self.ssl_context, timeout=_PROBE_TIMEOUT
            )
            if result.writer is None:
                log_buffer.log(
                    'ProxyDiag', f'{host} {result.method}: FAILED {result.error or "unknown error"}'
                )
                direct_failed = direct_failed or result.method == UpstreamMode.DIRECT_IP.value
                continue

            log_buffer.log('ProxyDiag', f'{host} {result.method}: OK via {result.endpoint}')
            first_working = first_working or result.method
            with contextlib.suppress(Exception):
                result.writer.close()
                await result.writer.wait_closed()

        if first_working is None:
            if len(transports) == 1:
                log_buffer.log(
                    'ProxyDiag',
                    'No proxy-capable upstream transport is configured. '
                    'VPN may not route Fleasion direct-IP sockets.',
                )
            return

        # Start AUTO on the transport that worked when direct IPs did not
        log_buffer.log('ProxyDiag', f'selected upstream mode for {host}: {first_working}')
        if (
            first_working != UpstreamMode.DIRECT_IP.value
            and direct_failed
            and isinstance(self.connector, AutoConnector)
        ):
            self.connector.prime_host(host, first_working)
