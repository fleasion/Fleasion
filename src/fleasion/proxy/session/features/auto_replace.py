"""Auto Replace rules applied to requests on the way out and responses on the way back."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from fleasion.proxy.http.encoding import decompress_body
from fleasion.proxy.http.message import with_target
from fleasion.proxy.http.reader import parse_message
from fleasion.proxy.http.responses import modified_request
from fleasion.proxy.inspection.auto_replace import (
    apply_body_rules,
    apply_header_rules,
    apply_query_rules,
    has_regex_rule,
)
from fleasion.proxy.inspection.preview import capture_preview
from fleasion.proxy.session.exchange import Verdict
from fleasion.proxy.types import Direction

from .base import SessionFeature

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fleasion.proxy.http.message import Headers
    from fleasion.proxy.session.exchange import Exchange
    from fleasion.proxy.types import AutoReplaceRule

# A dcz body is a specific binary encoding that text rules must not touch
_DICTIONARY_ENCODING = b'dcz'


def _remaining_encoding(payload: bytes, plain: bytes, headers: Headers) -> bytes | None:
    """The encoding of a body the proxy cannot decode, such as br, which rules must not touch."""
    encoding = headers.get(b'content-encoding', b'').lower()
    return encoding if encoding not in {b'', b'identity'} and plain == payload else None


async def _replace_body(
    rules: Sequence[AutoReplaceRule],
    direction: Direction,
    host: str,
    path: str,
    body: bytes,
    *,
    encoding: bytes | None,
) -> tuple[bytes, bool]:
    """Run the body rules, except on a body with an encoding that remains."""
    if encoding is not None:
        return body, False

    # A slow regex rule only holds up its own message when it runs in a thread
    if body and has_regex_rule(rules, direction, host, path):
        return await asyncio.to_thread(apply_body_rules, rules, direction, host, path, body)
    return apply_body_rules(rules, direction, host, path, body)


class AutoReplace(SessionFeature):
    """Runs independently of the Proxy tab toggles, as an always-on feature."""

    async def prepare(self, exchange: Exchange) -> Verdict:
        rules = self.proxy.auto_replace_rules
        if not rules:
            return Verdict.FORWARD

        # Collect every rule kind first, then rebuild the request once
        host = self.host
        path, query_changed = apply_query_rules(rules, host, exchange.path)
        headers, header_changed = apply_header_rules(
            rules, Direction.REQUEST, host, path, exchange.headers
        )
        plain = decompress_body(exchange.body.payload, headers)
        encoding = _remaining_encoding(exchange.body.payload, plain, headers)
        body, body_changed = await _replace_body(
            rules, Direction.REQUEST, host, path, plain, encoding=encoding
        )
        if not (query_changed or header_changed or body_changed):
            return Verdict.FORWARD

        # Reparse the rebuilt bytes, so byte-preserving forwards see the edit too
        first_line = (
            with_target(exchange.first_line, path) if query_changed else exchange.first_line
        )
        reparsed = await parse_message(modified_request(first_line, headers, body, encoding))
        if reparsed is None:
            return Verdict.FORWARD
        exchange.replace_request(*reparsed)

        if exchange.log_entry is not None:
            exchange.log_entry['request_raw'] = capture_preview(
                exchange.head.wire, exchange.body.wire
            )
            exchange.log_entry['method'] = exchange.method
            exchange.log_entry['path'] = exchange.path
        return Verdict.FORWARD

    async def rewrite_response(self, exchange: Exchange) -> None:
        """Run last, on whatever body the other features are about to send."""
        rules = self.proxy.auto_replace_rules
        response = exchange.require_response()
        if not rules or response.content_encoding == _DICTIONARY_ENCODING:
            return

        host = self.host
        path = exchange.path
        response.headers, header_changed = apply_header_rules(
            rules, Direction.RESPONSE, host, path, response.headers
        )
        plain = (
            response.payload
            if response.modified
            else decompress_body(response.payload, response.headers)
        )
        encoding = _remaining_encoding(response.body.payload, plain, response.headers)
        body, body_changed = await _replace_body(
            rules, Direction.RESPONSE, host, path, plain, encoding=encoding
        )
        if not (header_changed or body_changed):
            return

        # Either change sends the body plain, since its encoding header is dropped
        response.replace_payload(body)
        response.content_encoding = None
