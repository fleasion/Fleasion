"""Check that the animation scrubber stays usable in a narrow preview."""

from __future__ import annotations

import os

import pytest
from PySide6.QtWidgets import QApplication

from fleasion.widgets.preview.scrubber import Scrubber


@pytest.fixture
def scrubber() -> Scrubber:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    if QApplication.instance() is None:
        QApplication([])
    widget = Scrubber()
    widget.fit_time_to('12.34s / 12.34s')
    widget.show()
    return widget


def _resize(scrubber: Scrubber, width: int) -> None:
    scrubber.resize(width, scrubber.height())
    QApplication.processEvents()


def test_time_hides_when_narrow_and_returns_when_wide(scrubber: Scrubber) -> None:
    _resize(scrubber, 500)
    assert scrubber.time_label.isVisible()

    _resize(scrubber, 150)
    assert not scrubber.time_label.isVisible()
    assert scrubber.slider.width() == 150

    _resize(scrubber, 500)
    assert scrubber.time_label.isVisible()


def test_time_never_widens_the_minimum(scrubber: Scrubber) -> None:
    _resize(scrubber, 500)
    assert scrubber.minimumWidth() < 100
    _resize(scrubber, 1)
    assert scrubber.slider.width() >= 80


def test_longer_time_hides_without_a_resize(scrubber: Scrubber) -> None:
    _resize(scrubber, 260)
    assert scrubber.time_label.isVisible()
    scrubber.fit_time_to('123456.78s / 123456.78s' * 2)
    assert not scrubber.time_label.isVisible()
