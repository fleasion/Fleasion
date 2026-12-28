"""The job ID list sorts any server, keeps to the chosen order and is freed once closed."""

from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from shiboken6 import isValid

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

from fleasion.gui import subplace_joiner_tab as module
from fleasion.gui.subplace_joiner_tab import JobIdDialog, SubplaceJoinerTab

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


class _Roblox:
    """Answers each server list request when the test says so."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.answers: dict[int, dict[str, object]] = {}
        self.ready = threading.Condition()

    def get(self, url: str, **_kwargs: object) -> SimpleNamespace:
        with self.ready:
            number = len(self.urls)
            self.urls.append(url)
            self.ready.notify_all()
            assert self.ready.wait_for(lambda: number in self.answers, 5)
        payload = self.answers[number]
        return SimpleNamespace(
            status_code=200, raise_for_status=lambda: None, json=lambda: payload
        )

    def answer(self, number: int, cursor: str | None, *servers: dict[str, object]) -> None:
        with self.ready:
            assert self.ready.wait_for(lambda: len(self.urls) > number, 5)
            self.answers[number] = {'data': list(servers), 'nextPageCursor': cursor}
            self.ready.notify_all()


@pytest.fixture
def roblox(monkeypatch: pytest.MonkeyPatch) -> _Roblox:
    server = _Roblox()
    monkeypatch.setattr(module, 'requests', SimpleNamespace(get=server.get))
    return server


@pytest.fixture
def window() -> Iterator[QWidget]:
    app = QApplication.instance() or QApplication([])
    widget = QWidget()
    yield widget
    widget.deleteLater()
    app.processEvents()


def _wait_for(done: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if done():
            return True
        time.sleep(0.005)
    return False


def _jobs(dialog: JobIdDialog) -> list[str]:
    servers = dialog._list  # pyright: ignore[reportPrivateUsage]
    return [servers.item(row).data(Qt.ItemDataRole.UserRole) for row in range(servers.count())]


def _sort_by(dialog: JobIdDialog, sort: str) -> None:
    combo = dialog.findChild(QComboBox)
    assert combo is not None
    combo.setCurrentIndex(combo.findData(sort))


def test_servers_without_a_ping_are_sorted_last(roblox: _Roblox, window: QWidget) -> None:
    dialog = JobIdDialog(1, parent=window)
    roblox.answer(
        0, None, {'id': 'unknown', 'ping': None}, {'id': 'missing'}, {'id': 'far', 'ping': 200},
        {'id': 'near', 'ping': 20},
    )
    assert _wait_for(lambda: len(_jobs(dialog)) == 4)

    _sort_by(dialog, 'ping_asc')
    assert _jobs(dialog) == ['near', 'far', 'unknown', 'missing']
    _sort_by(dialog, 'ping_desc')
    assert _jobs(dialog) == ['far', 'near', 'unknown', 'missing']


def test_changing_the_order_while_a_page_loads_starts_from_its_first_page(
    roblox: _Roblox, window: QWidget
) -> None:
    dialog = JobIdDialog(1, parent=window)
    _sort_by(dialog, 'playing_desc')

    # The page of the old order arrives last
    roblox.answer(1, 'second-desc', {'id': 'full', 'playing': 9})
    assert _wait_for(lambda: _jobs(dialog) == ['full'])
    roblox.answer(0, 'second-asc', {'id': 'empty', 'playing': 1})
    QTest.qWait(100)

    dialog._load_more_btn.click()  # pyright: ignore[reportPrivateUsage]
    roblox.answer(2, None)
    assert ['sortOrder=Desc' in url for url in roblox.urls] == [False, True, True]
    assert roblox.urls[2].endswith('cursor=second-desc')


def test_sorting_by_ping_loads_more_of_the_same_order(roblox: _Roblox, window: QWidget) -> None:
    dialog = JobIdDialog(1, parent=window)
    roblox.answer(0, 'second-asc', {'id': 'empty', 'playing': 1})
    assert _wait_for(lambda: _jobs(dialog) == ['empty'])
    _sort_by(dialog, 'ping_asc')
    dialog._load_more_btn.click()  # pyright: ignore[reportPrivateUsage]
    roblox.answer(1, None)
    assert 'sortOrder=Asc' in roblox.urls[1]


@pytest.mark.parametrize('close_with', ['close', 'escape'])
def test_a_closed_dialog_is_freed_even_while_it_loads(
    close_with: str, roblox: _Roblox, window: QWidget, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[object] = []
    monkeypatch.setattr(threading, 'excepthook', errors.append)
    tab = SubplaceJoinerTab(window, defer_setup=True)
    before = set(threading.enumerate())
    tab._open_job_ids(1)  # pyright: ignore[reportPrivateUsage]
    (worker,) = set(threading.enumerate()) - before
    dialog = tab.findChild(JobIdDialog)
    assert dialog is not None

    if close_with == 'close':
        dialog.close()
    else:
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(dialog)

    roblox.answer(0, None, {'id': 'late'})
    worker.join(5)
    assert not worker.is_alive()
    assert errors == []
