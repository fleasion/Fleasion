"""Work advanced in small steps on the GUI thread."""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from fleasion.utils.qt.gui_work import GuiWork

if TYPE_CHECKING:
    from collections.abc import Callable, Generator


@pytest.fixture
def work() -> GuiWork:
    app = cast('QApplication', QApplication.instance() or QApplication([]))
    owner = QObject(app)
    return GuiWork(owner)


def _run(work: GuiWork, until: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not until() and time.monotonic() < deadline:
        QApplication.processEvents()


@pytest.mark.parametrize('last_step', [False, True])
def test_a_step_can_start_other_work(work: GuiWork, *, last_step: bool) -> None:
    ran: list[str] = []
    finished: list[bool] = []
    work.finished.connect(lambda: finished.append(True))

    def second() -> Generator[None]:
        ran.append('second')
        yield
        ran.append('second ended')

    def first() -> Generator[None]:
        yield
        work.start(second())
        if not last_step:
            yield
            ran.append('first went on')

    work.start(first())
    _run(work, lambda: bool(finished))

    assert ran == ['second', 'second ended']
    assert finished == [True]
    assert not work.running


def test_a_step_can_cancel_its_own_work(work: GuiWork) -> None:
    ran: list[str] = []

    def steps() -> Generator[None]:
        try:
            work.cancel()
            yield
            ran.append('went on')
        finally:
            ran.append('closed')

    work.start(steps())
    _run(work, lambda: bool(ran))

    assert ran == ['closed']
    assert not work.running
