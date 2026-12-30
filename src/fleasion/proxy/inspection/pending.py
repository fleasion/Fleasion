"""Traffic held open in the Proxy tab until the user forwards, edits or drops it."""

from __future__ import annotations

import asyncio
import contextlib
from concurrent.futures import Future, InvalidStateError
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fleasion.proxy.types import Direction, InterceptAction


class PendingIntercept:
    """A request or response held open, awaiting a forward or drop decision from the GUI.

    Attributes
    ----------
    entry_id : int
        The Proxy tab row the traffic belongs to.
    stage : Direction
        Whether the request or the response is held.
    data : bytearray
        The wire bytes to send, replaced when the user edits them.
    preview : str | None
        The text the GUI was given to show and edit, once it asked for one.
    """

    __slots__ = ('_decision', 'data', 'entry_id', 'preview', 'stage')

    def __init__(self, entry_id: int, stage: Direction, data: bytes) -> None:
        self.entry_id = entry_id
        self.stage = stage
        self.data = bytearray(data)
        self.preview: str | None = None
        self._decision: Future[InterceptAction] = Future()

    def decide(self, action: InterceptAction) -> None:
        """Let the traffic continue as *action* says, from any thread."""
        # Refused once decided, or once the connection ended
        with contextlib.suppress(InvalidStateError):
            self._decision.set_result(action)

    async def decision(self) -> InterceptAction:
        """Wait for the GUI without taking up a thread, as any number may be held."""
        return await asyncio.wrap_future(self._decision)
