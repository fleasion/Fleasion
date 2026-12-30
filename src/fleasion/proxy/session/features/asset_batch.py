"""Asset batches: the lookups that map asset IDs to CDN links, rewritten in both directions."""

from __future__ import annotations

import json
import time
import uuid
from http import HTTPMethod
from typing import TYPE_CHECKING

from fleasion.proxy.assets.delivery import is_asset_batch_path
from fleasion.proxy.assets.v3_batch import (
    decode_v3_request,
    decode_v3_response,
    encode_v3_request,
    encode_v3_response,
)
from fleasion.proxy.http.encoding import decompress_body
from fleasion.proxy.http.responses import local_response, modified_request
from fleasion.proxy.roblox_hosts import ASSET_DELIVERY_HOST
from fleasion.proxy.session.exchange import Verdict
from fleasion.utils import log_buffer

from .base import SessionFeature

if TYPE_CHECKING:
    from fleasion.proxy.assets.v3_batch import V3BatchRequest
    from fleasion.proxy.http.message import Headers
    from fleasion.proxy.session.exchange import Exchange

    from .base import SessionContext

_DECODABLE_ENCODINGS = frozenset({b'', b'identity', b'gzip', b'zstd'})
_COMPRESSED_ENCODINGS = frozenset({b'gzip', b'zstd'})

# Each reason a batch could not be read is reported at most this often
_PASSTHROUGH_LOG_SECONDS = 60.0
_passthrough_logged_at: dict[str, float] = {}


def is_batch_request(exchange: Exchange) -> bool:
    """Whether the request is a V1, V2 or V3 asset batch."""
    return (
        exchange.host == ASSET_DELIVERY_HOST
        and exchange.method.upper() == HTTPMethod.POST
        and is_asset_batch_path(exchange.path)
    )


def _is_v3(exchange: Exchange) -> bool:
    return exchange.path.split('?', 1)[0].rstrip('/') == '/v3/assets/batch'


def is_empty_json_array(body: bytes) -> bool:
    """Whether a batch body lists no entries."""
    return body.strip() == b'[]'


def _log_passthrough(reason: str) -> None:
    now = time.monotonic()
    last = _passthrough_logged_at.get(reason, -_PASSTHROUGH_LOG_SECONDS)
    if now - last < _PASSTHROUGH_LOG_SECONDS:
        return
    _passthrough_logged_at[reason] = now
    log_buffer.log('Replacer', f'Asset batch forwarded without replacements or removals: {reason}')


class AssetBatches(SessionFeature):
    """Rewrites batches for removals, ID swaps and CDN routing.

    The request drops removed entries and swaps IDs. The response, which is
    index-aligned with what was actually sent, then publishes the CDN links
    that concurrent CDN requests are waiting for.
    """

    def __init__(self, context: SessionContext) -> None:
        super().__init__(context)

        # Batches whose CDN routes are still pending, cleared even if the session dies
        self._pending: set[str] = set()

        # The batch in flight on this connection
        self._hooked = False
        self._batch_id = ''
        self._v3 = False
        self._v3_context: V3BatchRequest | None = None
        self._sent_body = b''
        self._scraper_body = b''

    def _finish(self, batch_id: str) -> None:
        """Forget a batch's pending routes and wake CDN requests waiting on them."""
        if batch_id not in self._pending:
            return
        self._pending.discard(batch_id)
        self.proxy.texture_stripper.discard_batch(batch_id)
        self.proxy.batch_routes.notify()

    def close(self) -> None:
        for batch_id in tuple(self._pending):
            self._finish(batch_id)

    #
    # Requests
    #

    async def prepare(self, exchange: Exchange) -> Verdict:
        self._hooked = False
        self._v3_context = None
        if not is_batch_request(exchange):
            return Verdict.FORWARD

        # Skip decoding entirely when nothing would read or change the batch
        proxy = self.proxy
        replacements = exchange.replacements
        self._hooked = (
            any(replacements)
            or proxy.texture_stripper.has_filtered_replacements()
            or proxy.cache_scraper.enabled
            or proxy.asset_trace.enabled
        )
        if not self._hooked:
            exchange.outgoing = exchange.wire
            return Verdict.FORWARD
        if exchange.had_trailers:
            msg = 'Cannot process asset batches carrying chunked trailers'
            raise ValueError(msg)

        self._v3 = _is_v3(exchange)
        request = self._decode(exchange)

        # A per-pair ID keeps parallel connections reusing the same request IDs apart
        self._batch_id = uuid.uuid4().hex
        self._pending.add(self._batch_id)
        payload = exchange.body.payload
        if request is None:
            self._sent_body = self._scraper_body = payload
            exchange.outgoing = exchange.wire
            return Verdict.FORWARD

        stripper = proxy.texture_stripper
        self._sent_body, self._scraper_body = await self._process_request(
            request, exchange.headers, self._batch_id
        )
        proxy.asset_trace.batch(request, self._sent_body, replacements)
        if self._v3:
            # Removed V3 entries are answered in V3's own error schema
            stripper.routes.mark_v3(self._batch_id)

        # Every entry was removed, so answer without asking Roblox
        if is_empty_json_array(self._sent_body) and not is_empty_json_array(request):
            removed = stripper.take_removed_response_items(self._batch_id)
            body = json.dumps({'assets': removed} if self._v3 else removed, separators=(',', ':'))
            self._finish(self._batch_id)
            return await self.context.answer(local_response(200, body.encode()))

        exchange.outgoing = self._outgoing(exchange, request)
        return Verdict.FORWARD

    async def _process_request(
        self, request: bytes, headers: Headers, batch_id: str
    ) -> tuple[bytes, bytes]:
        """Apply the rules on another thread, as replacements may have to be downloaded."""
        stripper = self.proxy.texture_stripper

        def process() -> tuple[bytes, bytes]:
            try:
                return stripper.process_batch_request(request, headers, batch_id)
            finally:
                stripper.routes.end_preparation(batch_id)

                # The session may have ended meanwhile, and will not clear these routes again
                if batch_id not in self._pending:
                    stripper.discard_batch(batch_id)

        # CDN requests arriving before the routes are queued have to know about the batch
        stripper.routes.begin_preparation(batch_id)
        try:
            return await self.context.run_waiting(process)
        finally:
            self.proxy.batch_routes.notify()

    def _decode(self, exchange: Exchange) -> bytes | None:
        """Return the batch as the replacer reads it, or None when it cannot be read.

        An unreadable batch is forwarded with its original compression, such as
        a dictionary-compressed or future format.
        """
        headers = exchange.headers
        payload = exchange.body.payload
        encoding = headers.get(b'content-encoding', b'').strip().lower()
        supported = encoding in _DECODABLE_ENCODINGS
        plain = decompress_body(payload, headers) if supported else payload
        decompressed = encoding not in _COMPRESSED_ENCODINGS or plain != payload

        # V3 nests its entries, so the replacer sees a normalized copy
        if supported and decompressed and self._v3:
            normalized = decode_v3_request(plain)
            if normalized is not None:
                request, self._v3_context = normalized
                return request
        elif supported and decompressed:
            return plain

        if any(exchange.replacements):
            if not supported:
                reason = f'unsupported content-encoding {encoding.decode(errors="replace")}'
            elif not decompressed:
                reason = 'request body could not be decompressed'
            else:
                reason = 'unrecognized V3 request envelope'
            _log_passthrough(reason)
        return None

    def _outgoing(self, exchange: Exchange, request: bytes) -> bytes:
        """Keep the original bytes when nothing changed, else send the rewritten batch."""
        if self._sent_body == request:
            return exchange.wire
        body = (
            encode_v3_request(self._sent_body, self._v3_context)
            if self._v3_context is not None
            else self._sent_body
        )
        if body is None:
            msg = 'Asset batch request could not be rebuilt as V3'
            raise ValueError(msg)
        return modified_request(exchange.first_line, exchange.headers, body)

    #
    # Responses
    #

    def needs_full_body(self, exchange: Exchange) -> bool:
        return self._hooked and is_batch_request(exchange)

    async def rewrite_response(self, exchange: Exchange) -> None:
        if not self.needs_full_body(exchange):
            return
        response = exchange.require_response()
        plain = decompress_body(response.payload, response.headers)

        # V3 wraps its results in {"assets": [...]}, which is restored on the way out
        response_context = None
        if self._v3 and self._v3_context is not None:
            normalized = decode_v3_response(plain)
            if normalized is not None:
                plain, response_context = normalized
        readable = not self._v3 or (self._v3_context is not None and response_context is not None)

        # Pending IDs are cleared for failed and partial batches too
        try:
            rewritten = (
                await self.context.run_waiting(
                    self.proxy.texture_stripper.process_batch_response,
                    self._sent_body,
                    plain,
                    exchange.headers,
                    self._batch_id,
                )
                if readable and not response.body.has_trailers and response.is_success
                else None
            )
        finally:
            self._finish(self._batch_id)

        if readable and self.proxy.cache_scraper.enabled:
            self.proxy.cache_scraper.process_batch_response(self._scraper_body, plain)
        if rewritten is None or rewritten == plain:
            return
        if response_context is None:
            response.replace_payload(rewritten)
            return
        rebuilt = encode_v3_response(rewritten, response_context)
        if rebuilt is None:
            msg = 'Asset batch response could not be rebuilt as V3'
            raise ValueError(msg)
        response.replace_payload(rebuilt)
