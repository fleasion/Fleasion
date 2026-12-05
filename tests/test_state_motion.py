"""State levels fade towards a control's state and rest there."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from fleasion.widgets.state_motion import HOVER, PRESS, animating, level, peek

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def widget() -> Iterator[QWidget]:
    existing = QApplication.instance()
    if not isinstance(existing, QApplication):
        QApplication([])
    target = QWidget()
    try:
        yield target
    finally:
        target.deleteLater()


def test_untouched_controls_track_nothing(widget: QWidget) -> None:
    assert level(widget, 'hover', on=False, fade=HOVER) == 0.0
    assert not animating(widget)


def test_level_rises_then_rests_at_one(widget: QWidget) -> None:
    assert level(widget, 'hover', on=True, fade=HOVER) < 1.0
    assert animating(widget)
    QTest.qWait(HOVER.rise + 120)
    assert not animating(widget)
    assert level(widget, 'hover', on=True, fade=HOVER) == 1.0


def test_short_press_still_pulses(widget: QWidget) -> None:
    level(widget, 'press', on=True, fade=PRESS)

    # Released at once: the fall starts from the floor, not from where the rise got to
    released = level(widget, 'press', on=False, fade=PRESS)
    assert released >= PRESS.floor - 0.01
    assert peek(widget, 'press', on=False) == pytest.approx(released, abs=0.05)
    QTest.qWait(PRESS.fall + 120)
    assert level(widget, 'press', on=False, fade=PRESS) == 0.0


def test_without_a_widget_levels_follow_the_state() -> None:
    assert level(None, 'hover', on=True, fade=HOVER) == 1.0
    assert level(None, 'hover', on=False, fade=HOVER) == 0.0
