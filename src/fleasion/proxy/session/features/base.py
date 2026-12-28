"""The hooks a session feature can implement."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from fleasion.proxy.session.daemon_executor import DaemonExecutor
from fleasion.proxy.session.exchange import Verdict

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.proxy.http.message import HttpHead
    from fleasion.proxy.session.client_writer import ClientWriter
    from fleasion.proxy.session.exchange import Exchange
    from fleasion.proxy.session.host import SessionHost
    from fleasion.proxy.session.upstream_link import UpstreamLink


_WAITING_EXECUTOR: Final = DaemonExecutor(max_workers=32, thread_name='fleasion-wait')
"""Threads for work that mostly waits on other servers.

They are apart from the proxy's own executor, so slow servers can't use up the
threads that serve replacement files, nor keep Fleasion open when it quits.
"""


@dataclass(frozen=True, slots=True)
class SessionContext:
    """What every feature of one session shares.

    Attributes
    ----------
    host : str
        The host the session serves. Every request on it targets this host.
    proxy : SessionHost
        Proxy-wide state and services.
    client : ClientWriter
        Where responses to the client are written.
    upstream : UpstreamLink
        The connection requests are forwarded on.
    """

    host: str
    proxy: SessionHost
    client: ClientWriter
    upstream: UpstreamLink

    async def run_blocking[*Args, R](self, function: Callable[[*Args], R], *args: *Args) -> R:
        """Run CPU-bound or disk work on the proxy's executor."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.proxy.executor, function, *args)

    async def run_waiting[*Args, R](self, function: Callable[[*Args], R], *args: *Args) -> R:
        """Run work that may wait on other servers, such as a replacement download."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_WAITING_EXECUTOR, function, *args)

    async def answer(self, response: bytes) -> Verdict:
        """Send a complete local response instead of contacting Roblox."""
        self.client.write(response)
        await self.client.drain()
        return Verdict.ANSWERED


class SessionFeature:
    """A feature applied to every request of a session.

    Features are created per session, so state that spans one exchange can
    live on the instance. Every hook does nothing unless overridden.
    """

    def __init__(self, context: SessionContext) -> None:
        self.context = context

    @property
    def host(self) -> str:
        return self.context.host

    @property
    def proxy(self) -> SessionHost:
        return self.context.proxy

    async def prepare(self, exchange: Exchange) -> Verdict:
        """Inspect or rewrite a request before it is forwarded, or answer it locally."""
        del exchange
        return Verdict.FORWARD

    def needs_full_body(self, exchange: Exchange) -> bool:
        """Whether the response must be buffered whole instead of streamed through."""
        del exchange
        return False

    def on_response_head(self, exchange: Exchange, head: HttpHead) -> None:
        """See the final response head before its body is read."""
        del exchange, head

    async def rewrite_response(self, exchange: Exchange) -> None:
        """Inspect or rewrite the buffered upstream response."""
        del exchange

    def outgoing_response(self, exchange: Exchange) -> bytes | None:
        """Supply the exact bytes to send to the client, overriding the default framing."""
        del exchange
        return None

    def on_sent(self, exchange: Exchange) -> None:
        """React to the response being written, before it is drained."""
        del exchange

    def on_delivered(self, exchange: Exchange) -> None:
        """React to the response reaching the client."""
        del exchange

    def close(self) -> None:
        """Release per-session state when the connection ends."""
