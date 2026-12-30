"""Waiting for work on other threads, and for Qt to handle its events."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest
from PySide6.QtCore import QCoreApplication

if TYPE_CHECKING:
    from collections.abc import Callable


def wait_until(condition: Callable[[], bool], seconds: float = 5) -> None:
    """Fail the test unless ``condition`` becomes true in time."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            pytest.fail(f'Still waiting after {seconds} seconds')
        time.sleep(0.005)


def process_events_until(condition: Callable[[], bool], seconds: float = 5) -> None:
    """Handle Qt events until ``condition`` is true, or fail the test."""

    def handled() -> bool:
        QCoreApplication.processEvents()
        return condition()

    wait_until(handled, seconds)
