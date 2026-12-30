"""Session time tracker."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from PySide6.QtCore import QTimer

if TYPE_CHECKING:
    from PySide6.QtCore import QObject

    from fleasion.config.settings import AppState

SAVE_INTERVAL_MS: Final = 5 * 60 * 1000
"""How often the total is recorded, which is the most a crash can lose."""


class TimeTracker:
    """Tracks cumulative 'time wasted' across sessions.

    Call ``init(saved_seconds)`` once at startup with the value loaded from
    settings.  ``get_total_seconds()`` returns stored + current-session elapsed.
    Call ``save(state)`` to record it in the app state (done on exit and periodically).
    """

    def __init__(self) -> None:
        self._saved_seconds: int = 0
        self._session_start: float = time.monotonic()

    def init(self, saved_seconds: int) -> None:
        """Initialise with the previously saved total."""
        self._saved_seconds = max(0, int(saved_seconds))
        self._session_start = time.monotonic()

    def get_total_seconds(self) -> int:
        """Return total seconds wasted (all sessions including current)."""
        return self._saved_seconds + int(time.monotonic() - self._session_start)

    def save(self, state: AppState) -> None:
        """Record the current total in the app state."""
        state.time_wasted_seconds = self.get_total_seconds()

    def save_regularly(self, state: AppState, parent: QObject) -> QTimer:
        """Record the total every few minutes for as long as ``parent`` lives."""
        timer = QTimer(parent)
        timer.timeout.connect(lambda: self.save(state))
        timer.start(SAVE_INTERVAL_MS)
        return timer

    @staticmethod
    def format_duration(seconds: int) -> str:
        """Format seconds as a human-readable string."""
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        if h:
            return f'{h}h {m}m {s}s'
        if m:
            return f'{m}m {s}s'
        return f'{s}s'


time_tracker = TimeTracker()

# This is a very important feature trust me bro!!
