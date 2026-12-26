"""The joiner opens the latest recent place and keeps trying until its places load."""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING

import pytest
import requests

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QTabWidget, QWidget

from fleasion.gui import subplace_joiner_tab as module
from fleasion.gui.subplace_joiner_tab import SubplaceJoinerTab

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


class _Tab(SubplaceJoinerTab):
    def __init__(self, failures: list[Exception]) -> None:
        self.failures = failures
        self.searches: list[str] = []
        super().__init__()

    def _resolve_current_user(self) -> None:
        pass

    def _fetch_place_name(self, place_id: str, callback: Callable[[str], object]) -> None:
        pass

    def _run_search(self, place_id: str, cancel_event: threading.Event) -> None:
        self.searches.append(place_id)
        if self.failures:
            raise self.failures.pop(0)

    def search(self, cancel_event: threading.Event) -> None:
        self._search_worker('1', cancel_event)

    def add_places(self, count: int) -> None:
        self._add_new_cards([(f'Place {i}', None, None, i, 1) for i in range(1, count + 1)])

    def placed(self) -> int:
        return self.results_grid.count()


@pytest.fixture(autouse=True)
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if QApplication.instance() is None:
        QApplication([])
    path = tmp_path / 'settings.json'
    monkeypatch.setattr(module, '_SETTINGS_FILE', path.name)
    monkeypatch.setattr(module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(module, '_SEARCH_RETRY_SECONDS', 0.0)
    return path


@pytest.mark.parametrize(('saved', 'opened'), [('["5", "7"]', '5'), ('[]', '')])
def test_first_visit_opens_the_latest_recent_place(settings: Path, saved: str, opened: str) -> None:
    settings.write_text(f'{{"recent_ids": {saved}}}')
    tab = _Tab([])
    assert not tab.PlaceID_search.text()
    tab.show()
    assert tab.PlaceID_search.text() == opened
    tab.close()


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(response=response)


def test_failed_search_is_repeated_until_it_loads() -> None:
    tab = _Tab([requests.ConnectTimeout(), _http_error(429), _http_error(503)])
    tab.search(threading.Event())
    assert len(tab.searches) == 4


@pytest.mark.parametrize(
    'error',
    [
        _http_error(404),
        RuntimeError('Invalid Place ID'),
        requests.exceptions.SSLError(),
        requests.exceptions.ProxyError(),
        requests.exceptions.InvalidURL(),
    ],
)
def test_search_that_cannot_work_is_not_repeated(error: Exception) -> None:
    tab = _Tab([error])
    tab.search(threading.Event())
    assert len(tab.searches) == 1


def test_replaced_search_stops() -> None:
    cancelled = threading.Event()
    cancelled.set()
    tab = _Tab([requests.ConnectTimeout()])
    tab.search(cancelled)
    assert tab.searches == []


def test_places_that_arrive_while_the_tab_is_hidden_are_laid_out() -> None:
    tabs = QTabWidget()
    tab = _Tab([])
    tabs.addTab(QWidget(), 'Other')
    tabs.addTab(tab, 'Joiner')
    tabs.show()
    tab.add_places(4)
    assert tab.placed() == 4
    tabs.setCurrentWidget(tab)
    QApplication.processEvents()
    assert tab.placed() == 4
    tabs.close()
