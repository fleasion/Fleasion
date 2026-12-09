"""Traffic held open in the Proxy tab until the user forwards, edits or drops it."""

from __future__ import annotations

import threading


class PendingIntercept:
    """A request or response held open, awaiting a forward or drop decision from the GUI.

    Attributes
    ----------
    entry_id : int
        The Proxy tab row the traffic belongs to.
    stage : str
        ``'request'`` or ``'response'``.
    data : bytearray
        The wire bytes to send, replaced when the user edits them.
    event : threading.Event
        Set once the GUI has decided.
    action : str | None
        The decision, ``'drop'`` or a forward.
    """

    __slots__ = ('action', 'data', 'entry_id', 'event', 'stage')

    def __init__(self, entry_id: int, stage: str, data: bytes) -> None:
        self.entry_id = entry_id
        self.stage = stage
        self.data = bytearray(data)
        self.event = threading.Event()
        self.action: str | None = None
