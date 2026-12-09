"""The client-facing writer every response of a session goes through."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING

from fleasion.proxy.errors import run_isolated
from fleasion.proxy.http.message import parse_status_code
from fleasion.proxy.inspection.preview import PREVIEW_CAPTURE_CAP
from fleasion.proxy.types import Direction, InterceptAction

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.proxy.inspection.traffic import TrafficInspector
    from fleasion.proxy.types import ProxyRequestLogEntry

log = logging.getLogger(__name__)


class ClientWriter:
    """Writes responses to the client while keeping the Proxy tab row up to date.

    Every response branch ends in ``write``, so status, size, timing and the
    preview are tallied here instead of in each branch. A response the user
    asked to pause is held in memory until ``flush_held_response`` gets the
    GUI's decision.
    """

    def __init__(self, writer: asyncio.StreamWriter, inspector: TrafficInspector) -> None:
        self._writer = writer
        self._inspector = inspector
        self._entry: ProxyRequestLogEntry | None = None
        self._started = 0.0
        self._status_captured = False

        # A held response and the acknowledgement owed once it is sent unedited
        self._held: bytearray | None = None
        self._delivery_ack: Callable[[], None] | None = None
        self._delivery_ack_expected: bytes | None = None

    @property
    def stream(self) -> asyncio.StreamWriter:
        """The underlying writer, for relaying an upgraded connection."""
        return self._writer

    def begin(self, entry: ProxyRequestLogEntry | None, *, hold: bool = False) -> None:
        """Start tallying a new response onto *entry*, holding it when asked."""
        self._entry = entry
        self._started = time.time()
        self._status_captured = False
        if entry is not None:
            entry['response_raw'] = bytearray()
        self._held = bytearray() if hold else None
        self._delivery_ack = None
        self._delivery_ack_expected = None

    def defer_delivery_acknowledgement(self, callback: Callable[[], None]) -> bool:
        """Run *callback* only once a held response reaches the client unedited.

        Returns False when the current response is not held. A dropped or
        edited response never runs the callback, so callers can keep any
        delivery-dependent retry state armed.
        """
        if self._held is None:
            return False
        self._delivery_ack = callback
        self._delivery_ack_expected = bytes(self._held)
        return True

    def write(self, data: bytes) -> None:
        entry = self._entry
        if entry is None or not data:
            if self._held is None:
                self._writer.write(data)
            return

        # Tally the Proxy tab row
        entry['size'] = entry.get('size', 0) + len(data)
        if not self._status_captured:
            status = parse_status_code(data.split(b'\r\n', 1)[0])
            if status:
                entry['status'] = status
                self._status_captured = True
        entry['ms'] = round((time.time() - self._started) * 1000)
        preview = entry.get('response_raw')
        if not isinstance(preview, bytearray):
            preview = bytearray(preview or b'')
            entry['response_raw'] = preview
        if len(preview) < PREVIEW_CAPTURE_CAP:
            preview.extend(data[: PREVIEW_CAPTURE_CAP - len(preview)])

        if self._held is not None:
            self._held.extend(data)
        else:
            self._writer.write(data)

    async def flush_held_response(self) -> None:
        """Release a held response once the GUI decides to forward, edit or drop it.

        The session calls this before reading each request and once more at
        the end, so it covers every branch that produced a response.
        """
        held = self._held
        if held is None:
            return
        entry = self._entry
        delivery_ack = self._delivery_ack
        delivery_ack_expected = self._delivery_ack_expected
        self._held = None
        self._delivery_ack = None
        self._delivery_ack_expected = None

        def acknowledge_if_unchanged(sent: bytes) -> None:
            if delivery_ack is None or sent != delivery_ack_expected:
                return
            run_isolated(
                delivery_ack,
                lambda exc: log.debug('Deferred response delivery acknowledgement failed: %s', exc),
            )

        if entry is None:
            self._writer.write(bytes(held))
            await self._writer.drain()
            acknowledge_if_unchanged(bytes(held))
            return

        # Wait for the GUI without blocking the event loop
        pending = self._inspector.hold(entry, Direction.RESPONSE, bytes(held))
        await asyncio.get_running_loop().run_in_executor(None, pending.event.wait)
        self._inspector.release(entry, Direction.RESPONSE)
        if pending.action is InterceptAction.DROP:
            entry['response_raw'] = bytearray(pending.data)
            entry['dropped_response'] = True
            with contextlib.suppress(Exception):
                self._writer.close()
            return

        sent = bytes(pending.data)
        entry['response_raw'] = bytearray(sent)
        entry['size'] = len(sent)
        status = parse_status_code(sent.split(b'\r\n', 1)[0])
        if status:
            entry['status'] = status
        self._writer.write(sent)
        await self._writer.drain()
        acknowledge_if_unchanged(sent)

    async def drain(self) -> None:
        await self._writer.drain()

    def close(self) -> None:
        self._writer.close()

    def is_closing(self) -> bool:
        return self._writer.is_closing()
