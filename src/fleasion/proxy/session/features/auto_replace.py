"""Auto Replace rules applied to requests on the way out and responses on the way back."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.proxy.http.encoding import decompress_body
from fleasion.proxy.http.message import with_target
from fleasion.proxy.http.reader import parse_message
from fleasion.proxy.http.responses import modified_request
from fleasion.proxy.inspection.auto_replace import (
    apply_body_rules,
    apply_header_rules,
    apply_query_rules,
)
from fleasion.proxy.inspection.preview import capture_preview
from fleasion.proxy.session.exchange import Verdict
from fleasion.proxy.types import Direction

from .base import SessionFeature

if TYPE_CHECKING:
    from fleasion.proxy.session.exchange import Exchange

# A dcz body is a specific binary encoding that text rules must not touch
_DICTIONARY_ENCODING = b'dcz'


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
        body, body_changed = apply_body_rules(rules, Direction.REQUEST, host, path, plain)
        if not (query_changed or header_changed or body_changed):
            return Verdict.FORWARD

        # Reparse the rebuilt bytes, so byte-preserving forwards see the edit too
        first_line = (
            with_target(exchange.first_line, path) if query_changed else exchange.first_line
        )
        reparsed = await parse_message(modified_request(first_line, headers, body))
        if reparsed is None:
            return Verdict.FORWARD
        exchange.replace_request(*reparsed)

        if exchange.log_entry is not None:
            exchange.log_entry['request_raw'] = capture_preview(
                exchange.head.wire, exchange.body.payload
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
        replaced, body_changed = apply_body_rules(rules, Direction.RESPONSE, host, path, plain)
        if not (header_changed or body_changed):
            return

        # Either change sends the body plain, since its encoding header is dropped
        response.replace_payload(replaced if body_changed else plain)
        response.content_encoding = None
