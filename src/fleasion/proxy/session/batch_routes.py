"""Wakes CDN requests that wait for an asset batch to publish its routes."""

from __future__ import annotations

import asyncio


class BatchRouteSignal:
    """Signals each completed asset batch to the CDN requests waiting on it.

    Each completion sets the current event and replaces it, so a waiter
    holding the old event wakes once and then waits on the next batch.
    """

    def __init__(self) -> None:
        self.event = asyncio.Event()
        """The event the next completed asset batch sets."""

    def notify(self) -> None:
        """Wake every request waiting for a completed asset batch."""
        event = self.event
        self.event = asyncio.Event()
        event.set()
