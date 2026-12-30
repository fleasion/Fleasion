"""Point the proxy's upstream connections at Roblox's real servers."""

from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from fleasion.config.settings import Settings
    from fleasion.proxy.addons import CacheScraper
    from fleasion.proxy.server import FleasionProxy
    from fleasion.proxy.system.windows_proxy import WindowsProxyInfo


from fleasion.proxy.system import dns, host_os
from fleasion.proxy.transport.upstream import HttpProxyConfig, Socks5ProxyConfig, UpstreamEndpoint
from fleasion.utils import log_buffer

_HOST_NAME: Final = re.compile(r'[\w-]+(?:\.[\w-]+)*\.?')
_MAX_HOST_LENGTH: Final = 253
_MAX_PORT: Final = 65535

#
# Endpoints
#


def refresh_real_upstream_endpoints(host: str) -> list[UpstreamEndpoint]:
    """Resolve fresh real routes after an intercepted host times out.

    At runtime the hosts file deliberately points intercepted names to
    loopback, so the normal resolver cannot supply a usable upstream IP.  The
    existing raw-DNS fallback bypasses that redirect.  Querying every fallback
    resolver here gives a transiently bad CDN/API edge a chance to be replaced
    without restarting Roblox or waiting out a transport cooldown.
    """
    normalized_host = str(host).strip().lower().rstrip('.')
    if not normalized_host:
        return []
    endpoints = dns.resolve_real_endpoints(
        {normalized_host},
        collect_all_public_fallbacks=True,
        public_dns_timeout=0.75,
    ).get(normalized_host, [])
    if endpoints:
        log_buffer.log(
            'Proxy',
            f'Runtime upstream endpoint refresh for {normalized_host}: '
            f'{", ".join(ep.ip for ep in endpoints if ep.ip)}',
        )
    return endpoints


def log_upstream_ip_coverage(
    hosts: set[str], real_endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]]
) -> None:
    for host in sorted(hosts):
        endpoints = real_endpoints.get(host) or []
        ips = [
            ip
            for ep in endpoints
            if (ip := ep.ip if isinstance(ep, UpstreamEndpoint) else str(ep)) is not None and ip
        ]
        if ips:
            log_buffer.log('Proxy', f'Upstream IP coverage: {host} -> {", ".join(ips)}')
        else:
            log_buffer.log('Proxy', f'Upstream IP coverage: {host} -> NO ROUTABLE IPS')


def endpoint_ip_candidates(
    real_endpoints: dict[str, list[UpstreamEndpoint]],
) -> dict[str, tuple[str, ...]]:
    """Return every usable IP for direct cache-scraper bypasses.

    The proxy already retries all resolved upstream endpoints.  Keeping only
    the first address for cache/pre-download traffic created an avoidable
    single-edge failure mode for assetdelivery and CDN downloads.
    """
    return {
        host: tuple(ep.ip for ep in eps if ep.ip)
        for host, eps in real_endpoints.items()
        if any(ep.ip for ep in eps)
    }


def set_proxy_upstream_endpoints(
    proxy: FleasionProxy, endpoints: dict[str, list[UpstreamEndpoint]]
) -> None:
    proxy.upstreams.set_endpoints(endpoints)


def set_cache_scraper_real_ips(scraper: CacheScraper, real_ips: dict[str, tuple[str, ...]]) -> None:
    scraper.set_real_ips(real_ips)


def set_cache_scraper_http_proxy_fallback(
    scraper: CacheScraper, proxy: HttpProxyConfig | None
) -> None:
    scraper.set_http_proxy_fallback(proxy)


#
# Transport settings
#


def log_system_proxy_info(info: WindowsProxyInfo, system_proxy: HttpProxyConfig | None) -> None:
    if host_os.IS_MACOS:
        http_enabled = 'yes' if info.macos_http_enabled else 'no'
        https_enabled = 'yes' if info.macos_https_enabled else 'no'
        log_buffer.log(
            'ProxyDiag',
            f'macOS HTTP proxy enabled: {http_enabled} server={info.macos_http_proxy_server or "none"}',
        )
        log_buffer.log(
            'ProxyDiag',
            f'macOS HTTPS proxy enabled: {https_enabled} server={info.macos_https_proxy_server or "none"}',
        )
        if info.macos_auto_config_url:
            log_buffer.log(
                'ProxyDiag',
                f'PAC detected: {info.macos_auto_config_url} unsupported for automatic upstream mode',
            )
        if system_proxy is not None:
            log_buffer.log(
                'ProxyDiag',
                f'System HTTP CONNECT candidate: {system_proxy.host}:{system_proxy.port}',
            )
        return

    wininet_enabled = 'yes' if info.wininet_enabled else 'no'
    log_buffer.log(
        'ProxyDiag',
        f'WinINET proxy enabled: {wininet_enabled} server={info.wininet_proxy_server or "none"}',
    )
    log_buffer.log('ProxyDiag', f'WinHTTP proxy: {info.winhttp_proxy_server or "none"}')
    if info.wininet_auto_config_url:
        log_buffer.log(
            'ProxyDiag',
            f'PAC detected: {info.wininet_auto_config_url} unsupported for automatic upstream mode',
        )
    if system_proxy is not None:
        log_buffer.log(
            'ProxyDiag',
            f'System HTTP CONNECT candidate: {system_proxy.host}:{system_proxy.port}',
        )


def log_upstream_transport_settings(
    *,
    configured_mode: str,
    effective_mode: str,
    system_proxy: HttpProxyConfig | None,
    manual_http_proxy: HttpProxyConfig | None,
    manual_socks5_proxy: Socks5ProxyConfig | None,
    asset_limit: int,
    cdn_limit: int,
) -> None:
    override = ''
    if effective_mode != configured_mode:
        override = f' effective={effective_mode}'
    system_state = (
        f'{system_proxy.host}:{system_proxy.port}' if system_proxy is not None else 'not detected'
    )
    manual_http_state = (
        f'{manual_http_proxy.host}:{manual_http_proxy.port}'
        if manual_http_proxy is not None
        else 'not configured'
    )
    manual_socks5_state = (
        f'{manual_socks5_proxy.host}:{manual_socks5_proxy.port}'
        if manual_socks5_proxy is not None
        else 'not configured'
    )
    log_buffer.log(
        'ProxyDiag',
        'Upstream transport settings: '
        f'configured={configured_mode}{override}; '
        f'system_proxy={system_state}; '
        f'manual_http_connect={manual_http_state}; '
        f'manual_socks5={manual_socks5_state}; '
        f'vpn_limits assetdelivery={asset_limit} cdn={cdn_limit}',
    )


def is_proxy_address(host: str, port: int) -> bool:
    """Whether a manual upstream proxy can be reached there. A login is never needed for that."""
    host = host.strip()
    if not 0 < port <= _MAX_PORT or len(host) > _MAX_HOST_LENGTH:
        return False
    if _HOST_NAME.fullmatch(host):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def manual_http_proxy(settings: Settings) -> HttpProxyConfig | None:
    """The configured HTTP CONNECT upstream proxy, or None without a usable address."""
    if not is_proxy_address(
        settings.upstream_http_connect_host, settings.upstream_http_connect_port
    ):
        return None
    return HttpProxyConfig(
        host=settings.upstream_http_connect_host,
        port=settings.upstream_http_connect_port,
        username=settings.upstream_http_connect_username or None,
        password=settings.upstream_http_connect_password or None,
    )


def manual_socks5_proxy(settings: Settings) -> Socks5ProxyConfig | None:
    """The configured SOCKS5 upstream proxy, or None without a usable address."""
    if not is_proxy_address(settings.upstream_socks5_host, settings.upstream_socks5_port):
        return None
    return Socks5ProxyConfig(
        host=settings.upstream_socks5_host,
        port=settings.upstream_socks5_port,
        username=settings.upstream_socks5_username or None,
        password=settings.upstream_socks5_password or None,
    )
