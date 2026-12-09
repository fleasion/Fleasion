"""Proxy tab: log each request and pause matching ones for the user to edit or drop."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

from fleasion.proxy.http.reader import parse_message
from fleasion.proxy.inspection.preview import capture_preview
from fleasion.proxy.session.exchange import Verdict
from fleasion.proxy.types import Direction, InterceptAction

from .base import SessionFeature

if TYPE_CHECKING:
    from fleasion.proxy.session.exchange import Exchange


class TrafficInspection(SessionFeature):
    """Shows requests in the Proxy tab while "intercept all" is on.

    Logging and pausing only make sense on a visible row, so both follow
    that toggle, for Fleasion's own feature hosts too. The other features
    work the same whether a row exists or not.
    """

    async def prepare(self, exchange: Exchange) -> Verdict:
        if not self.proxy.intercept_all_hosts:
            return Verdict.FORWARD

        inspector = self.proxy.inspector
        entry = inspector.record(self.host, 443, exchange.method, exchange.path, intercepted=True)
        entry['request_raw'] = capture_preview(exchange.head.wire, exchange.body.payload)
        exchange.log_entry = entry
        if not inspector.matches(self.host, exchange.path):
            return Verdict.FORWARD

        # Hold the request until the GUI forwards, edits or drops it
        pending = inspector.hold(entry, Direction.REQUEST, bytes(entry['request_raw']))
        await asyncio.get_running_loop().run_in_executor(None, pending.event.wait)
        inspector.release(entry, Direction.REQUEST)
        edited = bytes(pending.data)
        entry['request_raw'] = edited
        if pending.action is InterceptAction.DROP:
            entry['dropped_request'] = True
            entry['status'] = None
            with contextlib.suppress(Exception):
                self.context.client.close()
            return Verdict.CLOSE

        # Whatever the user left in the editor is the request from here on
        reparsed = await parse_message(edited)
        if reparsed is not None:
            exchange.replace_request(*reparsed)
            entry['method'] = exchange.method
            entry['path'] = exchange.path
        return Verdict.FORWARD

    def holds_response(self, exchange: Exchange) -> bool:
        """Whether the response should also wait for the user's decision."""
        return self.proxy.intercept_all_hosts and self.proxy.inspector.matches(
            self.host, exchange.path
        )
