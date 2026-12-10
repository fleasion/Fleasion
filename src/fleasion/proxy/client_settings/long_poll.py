"""Event-driven, bounded waits for unchanged ClientSettings responses."""

from __future__ import annotations

import asyncio
import threading
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

type FlagSignature = tuple[tuple[str, str], ...]

CLIENT_SETTINGS_MAX_HOLD_SECONDS = 4.5


class ClientSettingsHoldOutcome(StrEnum):
    """The reason a held ClientSettings response became ready."""

    EXPIRED = 'expired'
    CHANGED = 'changed'
    RESTARTED = 'restarted'
    DISCONNECTED = 'disconnected'


class ClientSettingsChangeSignal:
    """Wake outstanding proxy requests from the GUI or hotkey thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiters: dict[asyncio.Future[None], asyncio.AbstractEventLoop] = {}

    def subscribe(self) -> asyncio.Future[None]:
        """Register a waiter before checking its current flag signature."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        with self._lock:
            self._waiters[future] = loop
        return future

    def unsubscribe(self, future: asyncio.Future[None]) -> None:
        """Discard a completed, timed-out, or cancelled waiter."""
        with self._lock:
            self._waiters.pop(future, None)

    @staticmethod
    def _complete(future: asyncio.Future[None]) -> None:
        if not future.done():
            future.set_result(None)

    def notify(self) -> None:
        """Signal every outstanding waiter without touching another loop directly."""
        with self._lock:
            waiters = tuple(self._waiters.items())
        for future, loop in waiters:
            try:
                loop.call_soon_threadsafe(self._complete, future)
            except RuntimeError:
                # The proxy loop was shut down while a notification was in flight
                continue


async def wait_for_client_settings_change(
    original_signature: FlagSignature,
    original_generation: int,
    read_signature: Callable[[], FlagSignature],
    read_generation: Callable[[], int],
    connection_closing: Callable[[], bool],
    *,
    change_signal: ClientSettingsChangeSignal | None = None,
    max_hold_seconds: float = CLIENT_SETTINGS_MAX_HOLD_SECONDS,
    poll_seconds: float | None = None,
) -> ClientSettingsHoldOutcome:
    """Wait for a pushed change, retaining bounded fallback for external edits.

    Changes saved through ConfigManager wake immediately; externally edited
    settings are detected when the four-and-a-half-second hold expires
    """
    if not (0 <= max_hold_seconds <= CLIENT_SETTINGS_MAX_HOLD_SECONDS):
        msg = 'ClientSettings hold exceeds the validated safety margin'
        raise ValueError(msg)
    if poll_seconds is not None and poll_seconds <= 0:
        msg = 'ClientSettings change check interval must be positive'
        raise ValueError(msg)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_hold_seconds
    while True:
        # Subscribe before checking state to avoid missing concurrent changes
        waiter = change_signal.subscribe() if change_signal is not None else None
        try:
            if connection_closing():
                return ClientSettingsHoldOutcome.DISCONNECTED
            if read_generation() != original_generation:
                return ClientSettingsHoldOutcome.RESTARTED
            if read_signature() != original_signature:
                return ClientSettingsHoldOutcome.CHANGED
            remaining = deadline - loop.time()
            if remaining <= 0:
                return ClientSettingsHoldOutcome.EXPIRED
            if waiter is None:
                await asyncio.sleep(min(remaining, poll_seconds or remaining))
            else:
                try:
                    await asyncio.wait_for(waiter, timeout=remaining)
                except TimeoutError:
                    pass
        finally:
            if waiter is not None and change_signal is not None:
                change_signal.unsubscribe(waiter)
