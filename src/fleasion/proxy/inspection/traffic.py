"""The Proxy tab's view of live traffic: one row per request, some held for a decision."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING

from fleasion.proxy.types import Direction, InterceptAction

from .pending import PendingIntercept
from .preview import format_message, rebuild_edited_message

if TYPE_CHECKING:
    from fleasion.proxy.types import ProxyRequestLogEntry

# Older rows are dropped once the log holds this many
MAX_ENTRIES = 4000


class TrafficInspector:
    """Records requests for the Proxy tab and holds matching ones for the user.

    The GUI thread reads and resolves entries while proxy coroutines write
    them, so every collection is guarded by a lock. Entries are live dicts:
    callers fill in status, size and timing as they become known.
    """

    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self._max_entries = max_entries
        self._log_lock = threading.Lock()
        self._log: list[ProxyRequestLogEntry] = []
        self._next_id = 0
        self._match_text = ''
        self._pending_lock = threading.Lock()
        self._pending: dict[tuple[int, Direction], PendingIntercept] = {}

    #
    # Request log
    #

    def record(
        self, host: str, port: int, method: str, path: str, *, intercepted: bool
    ) -> ProxyRequestLogEntry:
        """Add a row and return it for the caller to keep updating.

        Decrypted hosts get one row per HTTP request. Tunneled hosts cannot be
        read, so they get one row per CONNECT instead.
        """
        with self._log_lock:
            entry: ProxyRequestLogEntry = {
                'id': self._next_id,
                'time': time.time(),
                'host': host,
                'port': port,
                'method': method,
                'path': path,
                'intercepted': intercepted,
                'status': None,
                'size': 0,
                'ms': None,
                'request_raw': None,
                'response_raw': None,
                'pending_stage': None,
                'was_intercepted': False,
            }
            self._next_id += 1
            self._log.append(entry)
            overflow = len(self._log) - self._max_entries
            if overflow > 0:
                del self._log[:overflow]
        return entry

    def entries(self) -> list[ProxyRequestLogEntry]:
        """Return a snapshot of every row."""
        with self._log_lock:
            return [entry.copy() for entry in self._log]

    def find(self, entry_id: int) -> ProxyRequestLogEntry | None:
        """Return the live row with *entry_id*, if it is still in the log."""
        with self._log_lock:
            return next((entry for entry in self._log if entry['id'] == entry_id), None)

    def clear(self) -> None:
        with self._log_lock:
            self._log.clear()

    def request_preview(self, entry: ProxyRequestLogEntry) -> str:
        """Readable request text for a row."""
        return self._preview(entry, Direction.REQUEST, entry.get('request_raw'))

    def response_preview(self, entry: ProxyRequestLogEntry) -> str:
        """Readable response text for a row."""
        return self._preview(entry, Direction.RESPONSE, entry.get('response_raw'))

    def _preview(
        self, entry: ProxyRequestLogEntry, stage: Direction, raw: bytes | bytearray | None
    ) -> str:
        text = asyncio.run(format_message(bytes(raw))) if raw else ''

        # Remembered so that submitting it unchanged is not taken for an edit
        with self._pending_lock:
            pending = self._pending.get((entry['id'], stage))
        if pending is not None:
            pending.preview = text
        return text

    #
    # Held traffic
    #

    def set_match(self, text: str) -> None:
        """Hold traffic whose host or path contains *text*. Empty text holds nothing."""
        self._match_text = (text or '').strip().lower()

    def matches(self, host: str, path: str) -> bool:
        text = self._match_text
        return bool(text) and (text in host.lower() or text in path.lower())

    def hold(self, entry: ProxyRequestLogEntry, stage: Direction, data: bytes) -> PendingIntercept:
        """Hold *data* for *entry* until ``submit`` is called for it."""
        pending = PendingIntercept(entry['id'], stage, data)
        with self._pending_lock:
            self._pending[entry['id'], stage] = pending
        entry['pending_stage'] = stage
        entry['was_intercepted'] = True
        return pending

    async def hold_until_decided(
        self, entry: ProxyRequestLogEntry, stage: Direction, data: bytes
    ) -> tuple[InterceptAction, bytes]:
        """Hold *data* until the GUI decides, returning the action and the bytes to act on."""
        pending = self.hold(entry, stage, data)
        try:
            action = await pending.decision()
        finally:
            self.release(entry, stage)
        return action, bytes(pending.data)

    def release(self, entry: ProxyRequestLogEntry, stage: Direction) -> None:
        """Forget a held stage once the proxy has acted on the decision."""
        with self._pending_lock:
            self._pending.pop((entry['id'], stage), None)
        if entry.get('pending_stage') == stage:
            entry['pending_stage'] = None

    def held(self) -> list[tuple[int, Direction]]:
        """Return the (entry id, stage) pairs currently awaiting a decision."""
        with self._pending_lock:
            return list(self._pending)

    def held_data(self, entry_id: int, stage: Direction) -> bytes | None:
        """Return the bytes currently held for a stage, edits included."""
        with self._pending_lock:
            pending = self._pending.get((entry_id, stage))
        return bytes(pending.data) if pending is not None else None

    def submit(
        self,
        entry_id: int,
        stage: Direction,
        action: InterceptAction,
        edited_text: str | None = None,
    ) -> bool:
        """Resolve a held stage with *action*, sending *edited_text* instead when given.

        The edited text is the preview layout the GUI shows, rebuilt into a
        framed message here. Whatever the user left as it was shown is sent
        from the held bytes, since a preview cannot stand in for binary,
        compressed or very large bodies. None keeps everything that is held,
        as for a bulk forward that left this entry alone.
        """
        with self._pending_lock:
            pending = self._pending.get((entry_id, stage))
        if pending is None:
            return False
        if edited_text is not None:
            pending.data = bytearray(
                rebuild_edited_message(edited_text, bytes(pending.data), pending.preview)
            )
        pending.decide(action)
        return True

    def drop_all(self) -> None:
        """Drop everything held, so no coroutine stays parked on the GUI during shutdown."""
        with self._pending_lock:
            held = list(self._pending.values())
            self._pending.clear()
        for pending in held:
            pending.decide(InterceptAction.DROP)
