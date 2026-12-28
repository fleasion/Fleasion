"""AUTO mode when the fallback proxy disappears during a direct-route cooldown."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast, override

from fleasion.proxy.transport.upstream import (
    AutoConnector,
    BaseUpstreamConnector,
    UpstreamConnectResult,
    UpstreamMode,
)

if TYPE_CHECKING:
    import ssl
    from collections.abc import Sequence

    from fleasion.proxy.transport.upstream import UpstreamEndpoint

_HOST = 'gamejoin.roblox.com'


class _Route(BaseUpstreamConnector):
    def __init__(self, method: str, *, works: bool) -> None:
        self.method = method
        self.works = works
        self.attempts = 0

    @override
    async def connect(
        self,
        host: str,
        endpoints: Sequence[UpstreamEndpoint],
        ssl_ctx: ssl.SSLContext | None,
        timeout: float,
    ) -> UpstreamConnectResult:
        self.attempts += 1
        writer = cast('asyncio.StreamWriter', object()) if self.works else None
        return UpstreamConnectResult(None, writer, self.method, host, error='refused')


def test_direct_is_retried_once_the_proxy_it_fell_back_to_is_gone() -> None:
    direct = _Route(UpstreamMode.DIRECT_IP.value, works=False)
    system = _Route('system_http_connect', works=True)
    connector = AutoConnector(direct=direct, system_http_proxy=system)

    def connect() -> UpstreamConnectResult:
        return asyncio.run(connector.connect(_HOST, [], None, 1.0))

    # One direct failure prefers the proxy for a while
    assert connect().method == system.method
    assert connect().method == system.method
    assert direct.attempts == 1

    direct.works, system.works = True, False
    result = connect()
    assert result.writer is not None
    assert result.method == direct.method

    # The recovered route is used first again
    assert connect().method == direct.method
    assert system.attempts == 3


def test_every_route_is_tried_only_once_when_all_fail() -> None:
    direct = _Route(UpstreamMode.DIRECT_IP.value, works=False)
    system = _Route('system_http_connect', works=False)
    connector = AutoConnector(direct=direct, system_http_proxy=system)
    for attempt in (1, 2):
        assert asyncio.run(connector.connect(_HOST, [], None, 1.0)).writer is None
        assert (direct.attempts, system.attempts) == (attempt, attempt)
