"""Connections that fail on one local port recover on another, without a firewall warning."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.transport import connections as connections_module
from fleasion.proxy.transport.upstream import (
    AutoConnector,
    BaseUpstreamConnector,
    DirectIpConnector,
    UpstreamConnectResult,
    UpstreamEndpoint,
)
from fleasion.proxy.transport.upstream_pool import (
    FIRST_ATTEMPT_TIMEOUT,
    UpstreamPool,
    UpstreamSettings,
)

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable, Sequence

    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.texture_stripper import TextureStripper

HOST = 'assetdelivery.roblox.com'
IP = '192.0.2.1'

# asyncio reports a socket Windows blocks as the first, blocking sockets as the second
ERROR_ACCESS_DENIED = 5
WSAEACCES = 10013


class _Writer:
    def __init__(self) -> None:
        self.data = b''

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


class _FlakyConnector(BaseUpstreamConnector):
    """Fails the first connections like a dead local port, then connects."""

    def __init__(self, failures: int, *, access_denied: bool = False) -> None:
        self.failures = failures
        self.access_denied = access_denied
        self.timeouts: list[float] = []
        self.contexts: list[ssl.SSLContext | None] = []

    async def connect(
        self,
        host: str,
        endpoints: Sequence[UpstreamEndpoint],
        ssl_ctx: ssl.SSLContext | None,
        timeout: float,
    ) -> UpstreamConnectResult:
        del host, endpoints
        self.timeouts.append(timeout)
        self.contexts.append(ssl_ctx)
        attempt = len(self.timeouts)
        await asyncio.sleep(0)
        if attempt <= self.failures:
            return UpstreamConnectResult(
                None, None, 'direct_ip', IP, error='refused', access_denied=self.access_denied
            )
        writer = cast('asyncio.StreamWriter', _Writer())
        return UpstreamConnectResult(asyncio.StreamReader(), writer, 'direct_ip', IP)


def _use(pool: UpstreamPool, connector: _FlakyConnector) -> None:
    pool.direct = connector
    pool.connector = AutoConnector(direct=connector)


def _pool(
    connector: _FlakyConnector, refresher: Callable[[str], list[str]] | None = None
) -> UpstreamPool:
    pool = UpstreamPool({HOST: [IP]}, UpstreamSettings(), refresher=refresher)
    _use(pool, connector)
    return pool


def test_a_silent_connection_is_replaced_early_by_a_new_one() -> None:
    connector = _FlakyConnector(failures=1)

    result = asyncio.run(_pool(connector).connect(HOST, timeout=10.0))

    assert result.writer is not None
    assert connector.timeouts == [FIRST_ATTEMPT_TIMEOUT, 10.0]


@pytest.mark.threaded_asyncio
def test_connections_failing_together_all_recover_after_one_refresh() -> None:
    refreshed: list[str] = []

    def refresh(host: str) -> list[str]:
        time.sleep(0.05)
        refreshed.append(host)
        return [IP]

    async def run() -> list[UpstreamConnectResult]:
        pool = _pool(_FlakyConnector(failures=3), refresh)
        return await asyncio.gather(*(pool.connect(HOST) for _ in range(3)))

    assert all(result.writer is not None for result in asyncio.run(run()))
    assert refreshed == [HOST]


@pytest.mark.threaded_asyncio
def test_a_failed_refresh_still_retries_the_known_address() -> None:
    def refresh(_host: str) -> list[str]:
        msg = 'DNS is unavailable'
        raise OSError(msg)

    result = asyncio.run(_pool(_FlakyConnector(failures=1), refresh).connect(HOST))

    assert result.writer is not None


def test_both_errors_are_kept_when_the_retry_fails_too() -> None:
    result = asyncio.run(_pool(_FlakyConnector(failures=2)).connect(HOST))

    assert result.writer is None
    assert result.error == 'direct_ip: refused | retry: refused'
    assert not result.access_denied


@pytest.mark.parametrize(
    ('error', 'denied'),
    [
        (PermissionError(13, 'Access is denied', None, ERROR_ACCESS_DENIED), True),
        (PermissionError(13, 'Access is denied', None, WSAEACCES), True),
        (TimeoutError(), False),
        (ConnectionResetError(), False),
    ],
)
def test_only_a_denied_socket_counts_as_blocked(
    monkeypatch: pytest.MonkeyPatch, error: OSError, *, denied: bool
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(asyncio, 'open_connection', fail)
    connector = AutoConnector(direct=DirectIpConnector())
    endpoints = [UpstreamEndpoint(host=HOST, ip=IP)]

    result = asyncio.run(connector.connect(HOST, endpoints, None, 1.0))

    assert result.access_denied is denied


@pytest.mark.parametrize(
    ('failures', 'denied', 'reply', 'reported'),
    [
        (1, False, b'HTTP/1.1 200', False),
        (2, False, b'HTTP/1.1 502', False),
        (2, True, b'HTTP/1.1 502', True),
    ],
)
def test_a_splice_retries_logs_and_only_warns_about_a_block(
    monkeypatch: pytest.MonkeyPatch,
    failures: int,
    reply: bytes,
    *,
    denied: bool,
    reported: bool,
) -> None:
    warnings: list[str] = []
    logged: list[str] = []

    def log(_category: str, message: str) -> None:
        logged.append(message)

    def warn(host: str, _error: str) -> None:
        warnings.append(host)

    monkeypatch.setattr(connections_module.log_buffer, 'log', log)
    connector = _FlakyConnector(failures, access_denied=denied)
    writer = _Writer()

    async def run() -> None:
        proxy = FleasionProxy(
            texture_stripper=cast('TextureStripper', SimpleNamespace()),
            cache_scraper=cast('CacheScraper', SimpleNamespace()),
            host_certs={},
            explicit_proxy=True,
            tls_splice=True,
            intercept_hosts={HOST},
            upstream_endpoints={HOST: [IP]},
            on_upstream_connect_failure=warn,
        )
        monkeypatch.setattr(proxy.splice, 'keys', SimpleNamespace())
        _use(proxy.upstreams, connector)
        reader = asyncio.StreamReader()
        reader.feed_data(f'CONNECT {HOST}:443 HTTP/1.1\r\nHost: {HOST}:443\r\n\r\n'.encode())
        reader.feed_eof()
        await proxy.connections.handle(reader, cast('asyncio.StreamWriter', writer))

    asyncio.run(run())

    assert writer.data.startswith(reply)
    assert connector.contexts == [None, None]
    assert warnings == ([HOST] if reported else [])
    failed = [message for message in logged if message.startswith('Upstream connect failed')]
    assert len(failed) == (1 if failures > 1 else 0)
