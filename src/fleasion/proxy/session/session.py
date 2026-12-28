"""The request loop of one intercepted HTTP/1 connection."""

from __future__ import annotations

import asyncio
import contextlib
from enum import Enum, auto
from http import HTTPMethod
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from fleasion.proxy.http.message import (
    EMPTY_BODY,
    HttpBody,
    host_header,
    keep_alive,
    parse_status_code,
)
from fleasion.proxy.http.reader import read_body, read_body_to_eof, read_head
from fleasion.proxy.http.relay import relay_body, relay_upgraded_streams
from fleasion.proxy.http.responses import (
    modified_response,
    reassembled_request,
    reassembled_response,
)
from fleasion.proxy.inspection.preview import log_snippet
from fleasion.proxy.roblox_hosts import ASSET_DELIVERY_HOST, CDN_HOSTS, GAMEJOIN_HOST
from fleasion.utils import log_buffer

from .client_writer import ClientWriter
from .exchange import NO_REPLACEMENTS, Exchange, UpstreamResponse, Verdict
from .features.asset_batch import AssetBatches
from .features.auto_replace import AutoReplace
from .features.base import SessionContext
from .features.cdn import CdnReplacements
from .features.client_settings import ClientSettings
from .features.direct_assets import DirectAssets
from .features.inspection import TrafficInspection
from .features.modules import ModuleInterceptors
from .upstream_link import UpstreamLink

if TYPE_CHECKING:
    from fleasion.proxy.http.message import HttpHead
    from fleasion.proxy.transport.upstream import UpstreamConnectResult

    from .features.base import SessionFeature
    from .host import SessionHost

_ASSET_HOSTS = frozenset({ASSET_DELIVERY_HOST, *CDN_HOSTS})
_DIAGNOSED_HOSTS = frozenset({ASSET_DELIVERY_HOST, GAMEJOIN_HOST, *CDN_HOSTS})
_SEND_ERRORS = (ConnectionResetError, BrokenPipeError, OSError)


@runtime_checkable
class _IncrementalCapable(Protocol):
    """A transport writer that says whether it can stream a response in pieces."""

    supports_incremental_responses: bool


class _Next(Enum):
    """What the loop does after an exchange."""

    CONTINUE = auto()
    CLOSE = auto()


class HttpSession:
    """Serves every request of one intercepted connection, one at a time.

    Parameters
    ----------
    proxy : SessionHost
        Proxy-wide state and services.
    host : str
        The host this connection serves.
    reader, writer : asyncio.StreamReader, asyncio.StreamWriter
        The decrypted client connection.
    upstream : UpstreamConnectResult | None
        An already authenticated upstream connection to use instead of
        opening one. It is never replaced once it closes.
    """

    def __init__(
        self,
        proxy: SessionHost,
        host: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        upstream: UpstreamConnectResult | None = None,
    ) -> None:
        self._proxy = proxy
        self._host = host
        self._reader = reader
        self._writer = writer
        self._verified_upstream = upstream is not None
        self._client = ClientWriter(writer, proxy.inspector)
        self._upstream = UpstreamLink(host, proxy, self._client, upstream)

        # Request rewriters run first, so the features see the final request
        context = SessionContext(host, proxy, self._client, self._upstream)
        self._inspection = TrafficInspection(context)
        self._auto_replace = AutoReplace(context)
        self._features: tuple[SessionFeature, ...] = (
            ClientSettings(context),
            DirectAssets(context),
            CdnReplacements(context),
            AssetBatches(context),
            ModuleInterceptors(context),
        )

        # Auto Replace sees the response last, after every other rewrite
        self._response_features = (*self._features, self._auto_replace)

    async def run(self, first_request: HttpHead) -> None:
        """Serve requests until either side closes, starting with *first_request*."""
        pending: HttpHead | None = first_request
        try:
            while True:
                # A held Proxy tab response is released before the next request
                await self._client.flush_held_response()

                head = pending or await read_head(self._reader)
                pending = None
                if head is None or await self._serve(head) is _Next.CLOSE:
                    return
        except asyncio.CancelledError:
            # Nobody is left to receive the response, so the user is not asked about it
            self._client.discard_held_response()
            raise
        finally:
            for feature in self._features:
                feature.close()
            with contextlib.suppress(Exception):
                await self._client.flush_held_response()
            self._upstream.close()

    async def _serve(self, head: HttpHead) -> _Next:
        exchange = await self._read_request(head)
        verdict = await self._prepare(exchange)
        if verdict is Verdict.CLOSE:
            return _Next.CLOSE
        if verdict is Verdict.ANSWERED:
            return _Next.CONTINUE if exchange.keep_alive else _Next.CLOSE

        if not await self._forward(exchange):
            return _Next.CLOSE
        return await self._relay_response(exchange)

    #
    # Requests
    #

    async def _read_request(self, head: HttpHead) -> Exchange:
        headers = head.headers

        # Every request on an authenticated TLS session must use its verified host
        if self._verified_upstream and host_header(headers) != self._host:
            msg = 'Request Host does not match authenticated session host'
            raise ValueError(msg)

        # The body is read before any feature runs, so a client waiting on
        # Expect: 100-continue is told to start its upload locally
        expect = {token.strip().lower() for token in headers.get(b'expect', b'').split(b',')}
        try:
            declared_length = int(headers.get(b'content-length', b'0'))
        except ValueError:
            declared_length = 0
        sent_continue = b'100-continue' in expect and (
            declared_length > 0 or b'chunked' in headers.get(b'transfer-encoding', b'').lower()
        )
        if sent_continue:
            self._writer.write(b'HTTP/1.1 100 Continue\r\n\r\n')
            await self._writer.drain()

        body = await read_body(self._reader, headers)
        return Exchange(self._host, head, body, sent_continue)

    async def _prepare(self, exchange: Exchange) -> Verdict:
        # The Proxy tab and Auto Replace may rewrite the request itself
        for rewriter in (self._inspection, self._auto_replace):
            verdict = await rewriter.prepare(exchange)
            if verdict is not Verdict.FORWARD:
                return verdict

        # Trailers may attest to the original request
        if exchange.had_trailers and (
            not exchange.body.has_trailers
            or exchange.head.wire != exchange.original_head_wire
            or exchange.body.wire != exchange.original_body_wire
        ):
            msg = 'Cannot rewrite an HTTP request carrying chunked trailers'
            raise ValueError(msg)

        self._client.begin(exchange.log_entry, hold=self._inspection.holds_response(exchange))
        self._load_replacements(exchange)
        for feature in self._features:
            verdict = await feature.prepare(exchange)
            if verdict is not Verdict.FORWARD:
                return verdict
        return Verdict.FORWARD

    def _load_replacements(self, exchange: Exchange) -> None:
        """Read the enabled replacement rules once per asset delivery request."""
        if self._host != ASSET_DELIVERY_HOST:
            exchange.replacements = NO_REPLACEMENTS
            return
        snapshot = self._proxy.texture_stripper.replacements.current()
        exchange.replacements = snapshot.maps
        trace = self._proxy.asset_trace
        if trace.enabled:
            trace.rule_state(snapshot.maps, list(snapshot.enabled_configs))

    async def _forward(self, exchange: Exchange) -> bool:
        """Send the request upstream, re-framed only when something changed it."""
        outgoing = exchange.outgoing
        if outgoing is None:
            outgoing = self._default_outgoing(exchange)
        if not await self._upstream.ensure(exchange.path):
            return False

        writer = self._upstream.writer
        writer.write(outgoing)
        try:
            await writer.drain()
        except _SEND_ERRORS:
            return False
        return True

    def _default_outgoing(self, exchange: Exchange) -> bytes:
        unchanged = (
            exchange.upstream_first_line == exchange.first_line
            and exchange.upstream_headers is exchange.headers
        )
        if exchange.had_trailers and not unchanged:
            msg = 'Cannot alter HTTP request headers carrying chunked trailers'
            raise ValueError(msg)
        if unchanged and (
            self._proxy.preserve_unmodified_wire(self._host) or exchange.had_trailers
        ):
            return exchange.wire
        return reassembled_request(
            exchange.upstream_first_line, exchange.upstream_headers, exchange.body.payload
        )

    #
    # Responses
    #

    async def _relay_response(self, exchange: Exchange) -> _Next:
        head = await self._read_final_head(exchange)
        if head is None:
            return _Next.CLOSE
        status = parse_status_code(head.first_line)
        for feature in self._features:
            feature.on_response_head(exchange, head)

        # After Switching Protocols the connection is no longer HTTP
        if status == 101:
            self._client.write(head.wire)
            await self._client.drain()
            await self._client.flush_held_response()
            await relay_upgraded_streams(
                self._reader, self._writer, self._upstream.reader, self._upstream.writer
            )
            return _Next.CLOSE

        has_body = (
            exchange.method.upper() != HTTPMethod.HEAD
            and status not in {204, 304}
            and not 100 <= status < 200
        )
        close_delimited = (
            has_body
            and b'content-length' not in head.headers
            and b'transfer-encoding' not in head.headers
        )
        if self._can_stream(exchange, status):
            size = await relay_body(
                self._upstream.reader, self._client, head.headers, head.wire, has_body=has_body
            )
            self._proxy.asset_trace.response(
                self._host, exchange.path, status, size, location=head.headers.get(b'location')
            )
            return self._after_response(exchange, head, close_delimited=close_delimited)

        body = await self._read_response_body(
            head, has_body=has_body, close_delimited=close_delimited
        )
        response = UpstreamResponse(head, body, status, has_body, close_delimited)
        exchange.response = response
        self._log_upstream_status(exchange, response)
        self._proxy.asset_trace.response(
            self._host,
            exchange.path,
            status,
            len(response.payload),
            location=response.headers.get(b'location'),
        )

        for feature in self._response_features:
            await feature.rewrite_response(exchange)
        if response.body.has_trailers and response.modified:
            msg = 'Cannot rewrite an HTTP response carrying chunked trailers'
            raise ValueError(msg)

        if not await self._deliver(exchange, response):
            return _Next.CLOSE
        return self._after_response(exchange, head, close_delimited=close_delimited)

    async def _read_final_head(self, exchange: Exchange) -> HttpHead | None:
        """Read past provisional responses, forwarding them without completing the request."""
        while True:
            head = await read_head(self._upstream.reader)
            if head is None:
                return None
            status = parse_status_code(head.first_line)
            if not 100 <= status < 200 or status == 101:
                return head

            # The client already got its 100 Continue from the proxy
            if not (exchange.sent_continue and status == 100):
                self._writer.write(head.wire)
                await self._writer.drain()

    def _can_stream(self, exchange: Exchange, status: int) -> bool:
        """Stream untouched asset downloads instead of buffering them whole.

        Large files then reach the client as they arrive. Anything that
        inspects or rewrites the payload needs the buffered path.
        """
        proxy = self._proxy
        if self._host not in _ASSET_HOSTS or status >= 400:
            return False
        if proxy.cache_scraper.enabled or proxy.auto_replace_rules or proxy.intercept.all_hosts:
            return False
        if (
            isinstance(self._writer, _IncrementalCapable)
            and not self._writer.supports_incremental_responses
        ):
            return False
        return not any(feature.needs_full_body(exchange) for feature in self._features)

    async def _read_response_body(
        self, head: HttpHead, *, has_body: bool, close_delimited: bool
    ) -> HttpBody:
        # HEAD, 1xx, 204 and 304 responses have no body even with a Content-Length
        if not has_body:
            return EMPTY_BODY
        reader = self._upstream.reader

        # Unframed HTTP/1 responses end when Roblox closes the connection
        if close_delimited:
            payload = await read_body_to_eof(reader)
            return HttpBody(wire=payload, payload=payload, was_chunked=False)
        return await read_body(reader, head.headers)

    def _log_upstream_status(self, exchange: Exchange, response: UpstreamResponse) -> None:
        """Note join traffic and explain failed asset and join requests in the log."""
        host = self._host
        status = response.status
        if host == GAMEJOIN_HOST and 200 <= status < 400:
            self._proxy.traffic_watch.note_gamejoin()
        if status < 400 or host not in _DIAGNOSED_HOSTS:
            return

        path = exchange.path[:180]
        body = response.payload
        content_type = response.headers.get(b'content-type', b'').decode('ascii', errors='replace')

        # Rate limits and rejections get the details needed to tell them apart
        if status in {400, 429} and host in _ASSET_HOSTS:
            retry_after = response.headers.get(b'retry-after', b'').decode(
                'ascii', errors='replace'
            )
            preview = (
                body[:300].decode('utf-8', errors='replace').replace('\r', ' ').replace('\n', ' ')
            )
            log_buffer.log(
                'Proxy',
                f'Upstream HTTP {status} from {host}{path} '
                f'content-type={content_type or "unknown"} body={len(body)} bytes '
                f'retry-after={retry_after or "none"} preview={preview!r}',
            )
            return

        snippet = log_snippet(body)
        snippet_text = f' snippet={snippet}' if snippet else ''
        log_buffer.log(
            'Proxy',
            f'Upstream HTTP {status} from {host}{path} '
            f'content-type={content_type or "unknown"} body={len(body)} bytes{snippet_text}',
        )

    async def _deliver(self, exchange: Exchange, response: UpstreamResponse) -> bool:
        """Send the final response, returning False when the client is gone."""
        self._client.write(self._outgoing_response(exchange, response))
        for feature in self._features:
            feature.on_sent(exchange)
        try:
            await self._client.drain()
        except _SEND_ERRORS:
            return False
        for feature in self._features:
            feature.on_delivered(exchange)
        return True

    def _outgoing_response(self, exchange: Exchange, response: UpstreamResponse) -> bytes:
        if response.local_answer is not None:
            return response.local_answer
        for feature in self._features:
            outgoing = feature.outgoing_response(exchange)
            if outgoing is not None:
                return outgoing

        # Unchanged bodies keep their exact framing whenever that matters
        head = response.head
        if response.body.has_trailers:
            return head.wire + response.body.wire
        if response.modified and response.has_body:
            return modified_response(
                head.first_line,
                response.headers,
                response.payload,
                content_encoding=response.outgoing_encoding,
            )
        if not response.modified and self._proxy.preserve_unmodified_wire(self._host):
            return head.wire + response.body.wire

        # Whatever a feature made of a missing body, only its header edits count
        payload = response.payload if response.has_body else b''
        return reassembled_response(
            head.first_line, response.headers, payload, bodyless=not response.has_body
        )

    def _after_response(
        self, exchange: Exchange, head: HttpHead, *, close_delimited: bool
    ) -> _Next:
        if (
            close_delimited
            or not exchange.keep_alive
            or not keep_alive(head.first_line, head.headers)
        ):
            return _Next.CLOSE
        return _Next.CONTINUE
