"""Work advanced in small steps on the GUI thread."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject

from fleasion.utils.qt.gui_work import GuiWork
from tests.waiting import process_events_until

if TYPE_CHECKING:
    from collections.abc import Generator

    from PySide6.QtWidgets import QApplication


@pytest.fixture
def work(qapp: QApplication) -> GuiWork:
    owner = QObject(qapp)
    return GuiWork(owner)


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
    process_events_until(lambda: bool(finished))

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
    process_events_until(lambda: bool(ran))

    assert ran == ['closed']
    assert not work.running
