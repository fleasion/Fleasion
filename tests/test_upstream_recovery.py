"""Connections that fail on one local port recover on another, without a firewall warning."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.transport import connections as connections_module
from fleasion.proxy.transport import upstream_pool as upstream_pool_module
from fleasion.proxy.transport.upstream import (
    AutoConnector,
    BaseUpstreamConnector,
    DirectIpConnector,
    UpstreamConnectResult,
    UpstreamEndpoint,
)
from fleasion.proxy.transport.upstream_pool import (
    QUICK_ATTEMPT_TIMEOUT,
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
NEW_IP = '192.0.2.2'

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
        self.targets: list[list[str | None]] = []

    async def connect(
        self,
        host: str,
        endpoints: Sequence[UpstreamEndpoint],
        ssl_ctx: ssl.SSLContext | None,
        timeout: float,
    ) -> UpstreamConnectResult:
        del host
        self.targets.append([endpoint.ip for endpoint in endpoints])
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


def _splice_proxy(
    monkeypatch: pytest.MonkeyPatch,
    connector: _FlakyConnector,
    warn: Callable[[str, str], None],
) -> FleasionProxy:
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
    return proxy


def _connect_request() -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(f'CONNECT {HOST}:443 HTTP/1.1\r\nHost: {HOST}:443\r\n\r\n'.encode())
    reader.feed_eof()
    return reader


def test_a_silent_connection_is_replaced_early_by_a_new_one() -> None:
    connector = _FlakyConnector(failures=1)

    result = asyncio.run(_pool(connector).connect(HOST, timeout=10.0))

    assert result.writer is not None
    assert connector.timeouts == [QUICK_ATTEMPT_TIMEOUT, QUICK_ATTEMPT_TIMEOUT]


def test_a_dropped_connection_keeps_its_address_without_asking_dns() -> None:
    refreshed: list[str] = []

    def refresh(host: str) -> list[str]:
        refreshed.append(host)
        return [NEW_IP]

    connector = _FlakyConnector(failures=1)

    result = asyncio.run(_pool(connector, refresh).connect(HOST))

    assert result.writer is not None
    assert connector.targets == [[IP], [IP]]
    assert refreshed == []


@pytest.mark.threaded_asyncio
def test_the_last_attempt_has_the_full_timeout_and_keeps_the_old_address() -> None:
    connector = _FlakyConnector(failures=2)

    result = asyncio.run(_pool(connector, lambda _host: [NEW_IP]).connect(HOST, timeout=10.0))

    assert result.writer is not None
    assert connector.timeouts == [QUICK_ATTEMPT_TIMEOUT, QUICK_ATTEMPT_TIMEOUT, 10.0]
    assert connector.targets[-1] == [NEW_IP, IP]


@pytest.mark.threaded_asyncio
def test_an_unreachable_refreshed_address_does_not_replace_a_working_one() -> None:
    # The fake reports IP as the address that connected, never NEW_IP
    pool = _pool(_FlakyConnector(failures=2), lambda _host: [NEW_IP])

    result = asyncio.run(pool.connect(HOST))

    assert result.endpoint == IP
    assert [endpoint.ip for endpoint in pool.endpoints_for(HOST)] == [IP, NEW_IP]


@pytest.mark.threaded_asyncio
def test_connections_failing_together_all_recover_after_one_slow_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(upstream_pool_module, 'ENDPOINT_REFRESH_COOLDOWN_SECONDS', 0.1)
    refreshed: list[str] = []

    def refresh(host: str) -> list[str]:
        # Longer than the cooldown, which must not let the others refresh again
        time.sleep(0.2)
        refreshed.append(host)
        return [IP]

    async def run() -> list[UpstreamConnectResult]:
        pool = _pool(_FlakyConnector(failures=6), refresh)
        return await asyncio.gather(*(pool.connect(HOST) for _ in range(3)))

    assert all(result.writer is not None for result in asyncio.run(run()))
    assert refreshed == [HOST]


@pytest.mark.threaded_asyncio
def test_a_failed_refresh_still_retries_the_known_address() -> None:
    def refresh(_host: str) -> list[str]:
        msg = 'DNS is unavailable'
        raise OSError(msg)

    result = asyncio.run(_pool(_FlakyConnector(failures=2), refresh).connect(HOST))

    assert result.writer is not None


def test_every_error_is_kept_when_all_attempts_fail() -> None:
    result = asyncio.run(_pool(_FlakyConnector(failures=3)).connect(HOST))

    assert result.writer is None
    assert result.error == (
        'attempt 1: direct_ip: refused | attempt 2: direct_ip: refused '
        '| attempt 3: direct_ip: refused'
    )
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
        (3, False, b'HTTP/1.1 502', False),
        (3, True, b'HTTP/1.1 502', True),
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
        proxy = _splice_proxy(monkeypatch, connector, warn)
        await proxy.connections.handle(_connect_request(), cast('asyncio.StreamWriter', writer))

    asyncio.run(run())

    assert writer.data.startswith(reply)
    assert connector.contexts == [None] * min(failures + 1, 3)
    assert warnings == ([HOST] if reported else [])
    failed = [message for message in logged if message.startswith('Upstream connect failed')]
    assert len(failed) == (1 if failures > 1 else 0)


def test_a_block_is_reported_even_if_the_client_already_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ResetWriter(_Writer):
        async def drain(self) -> None:
            raise ConnectionResetError

    warnings: list[str] = []
    logged: list[str] = []

    def log(_category: str, message: str) -> None:
        logged.append(message)

    def warn(host: str, _error: str) -> None:
        warnings.append(host)

    monkeypatch.setattr(connections_module.log_buffer, 'log', log)

    async def run() -> None:
        proxy = _splice_proxy(monkeypatch, _FlakyConnector(3, access_denied=True), warn)
        client = cast('asyncio.StreamWriter', _ResetWriter())
        with pytest.raises(ConnectionResetError):
            await proxy.connections.handle(_connect_request(), client)

    asyncio.run(run())

    assert warnings == [HOST]
    assert any(message.startswith('Upstream connect failed') for message in logged)
