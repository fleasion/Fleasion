"""The joiner lists, dates, names and joins every place without holding up the window."""

from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Never
from unittest.mock import Mock

import pytest
import requests

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QInputDialog, QMenu, QPushButton

from fleasion.gui import rando_stuff_tab, subplace_joiner_tab as module
from fleasion.gui.subplace_joiner_tab import SubplaceJoinerTab
from fleasion.gui.unreadable_files import UnreadableFileNotice

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from PySide6.QtGui import QAction

ROOT = 1


class _Tab(SubplaceJoinerTab):
    """The tab without the lookups it starts by itself."""

    def _resolve_current_user(self) -> None:
        pass

    def _search_worker(self, place_id: str, cancel_event: threading.Event) -> None:
        pass

    def _resolve_place_name(self, place_id: str, cookie: str = '') -> str | None:
        pass

    @staticmethod
    def read_settings(path: Path) -> tuple[list[str], list[str], dict[str, str]]:
        return SubplaceJoinerTab._read_settings_file(path)

    def list_places(self, *places: tuple[int, str]) -> None:
        self._add_new_cards([(name, None, None, pid, ROOT) for pid, name in places])

    def listed(self) -> list[tuple[int | None, str]]:
        return [(card.place_id, card.name_label.text()) for card in self._cards]

    def date_places(self, *dates: tuple[int, str]) -> None:
        self._update_cards([(pid, created, created) for pid, created in dates])

    def created(self) -> dict[int | None, str | None]:
        return {card.place_id: card.created_iso for card in self._cards}

    def search(self, cancel_event: threading.Event) -> None:
        self._run_search('1', cancel_event)

    def dates_of(self, cancel_event: threading.Event) -> tuple[str | None, str | None]:
        return self._fetch_asset_timestamps(5, 'cookie', cancel_event)

    def join(self, place_id: int, job_id: str = '') -> None:
        self._join_place(place_id, ROOT, job_id)

    def joining(self) -> bool:
        return self._join_lock.locked()

    def notices(self) -> list[str]:
        labels = self.findChildren(UnreadableFileNotice)
        return [label.text() for label in labels if label.isVisible()]

    def sidebar_names(self) -> list[str]:
        layouts = (self.recent_layout, self.fav_layout)
        items = [layout.itemAt(i) for layout in layouts for i in range(layout.count())]
        return [
            button.toolTip()
            for item in items
            if item is not None and isinstance(button := item.widget(), QPushButton)
        ]

    def open_menu(self, place_id: str) -> None:
        self._show_sidebar_context_menu(place_id, self.search_btn, self.pos())

    def place_name(self, place_id: str, callback: Callable[[str], object]) -> None:
        self._fetch_place_name(place_id, callback)


@pytest.fixture(autouse=True)
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / 'settings.json'
    monkeypatch.setattr(module, '_primary_settings_path', lambda: path)
    monkeypatch.setattr(module, '_legacy_settings_path', lambda: tmp_path / 'legacy.json')
    monkeypatch.setattr(module, '_SEARCH_RETRY_SECONDS', 0.0)
    monkeypatch.setattr(module, '_get_default_thumb_bytes', lambda: None)
    monkeypatch.setattr(module, '_get_roblosecurity', Mock(return_value=None))
    return path


@pytest.fixture
def new_tab() -> Iterator[Callable[[], _Tab]]:
    app = QApplication.instance() or QApplication([])
    tabs: list[_Tab] = []

    def build() -> _Tab:
        tabs.append(_Tab())
        return tabs[-1]

    yield build
    for widget in tabs:
        widget.deleteLater()
    app.processEvents()


@pytest.fixture
def tab(new_tab: Callable[[], _Tab]) -> _Tab:
    return new_tab()


def _wait_for(done: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if done():
            return True
        time.sleep(0.005)
    return False


#
# Cards
#


def test_places_with_the_same_name_are_all_listed_with_their_own_dates(tab: _Tab) -> None:
    tab.list_places((1, 'Lobby'), (2, 'Match'), (3, 'Match'))
    tab.list_places((3, 'Match'))
    assert tab.listed() == [(1, 'Lobby'), (2, 'Match'), (3, 'Match')]

    tab.date_places((2, '2020-01-01T00:00:00Z'), (3, '2021-01-01T00:00:00Z'))
    assert tab.created() == {1: None, 2: '2020-01-01T00:00:00Z', 3: '2021-01-01T00:00:00Z'}


#
# Lookups
#


class _Overloaded:
    """A server that answers every request with a temporary error."""

    def __init__(self, on_request: Callable[[], object] = lambda: None) -> None:
        self.requests = 0
        self.on_request = on_request

    def get(self, *_args: object, **_kwargs: object) -> Never:
        self.requests += 1
        self.on_request()
        if self.requests > 50:
            pytest.fail('The lookup never gives up')
        response = requests.Response()
        response.status_code = 503
        raise requests.HTTPError(response=response)


def test_date_lookups_give_up_on_an_overloaded_server(
    tab: _Tab, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _Overloaded()
    monkeypatch.setattr(tab, '_get', server.get)
    monkeypatch.setattr(module, 'time', SimpleNamespace(sleep=Mock()))
    monkeypatch.setattr(module, '_MAX_SEARCH_RETRY_SECONDS', 0.0)
    assert tab.dates_of(threading.Event()) == (None, None)
    assert server.requests > 1


def test_date_lookups_stop_with_their_search(tab: _Tab, monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled = threading.Event()
    server = _Overloaded(cancelled.set)
    monkeypatch.setattr(tab, '_get', server.get)
    monkeypatch.setattr(module, 'time', SimpleNamespace(sleep=Mock()))
    assert tab.dates_of(cancelled) == (None, None)
    assert server.requests == 1


def _signed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody is signed in, so waiting for a login on macOS never ends."""

    def wait_forever(**_kwargs: object) -> Never:
        raise AssertionError('Waited for a login')

    monkeypatch.setattr(module, '_get_roblosecurity', Mock(return_value=None))
    monkeypatch.setattr(module, '_wait_for_roblosecurity', wait_forever)


def test_signed_out_users_still_get_thumbnails_and_dates(
    tab: _Tab, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_out(monkeypatch)
    loaded: list[str] = []
    done = threading.Barrier(3)

    def load_thumbnails(*_args: object) -> None:
        loaded.append('thumbnails')
        done.wait(3)

    def load_dates(*_args: object) -> None:
        loaded.append('dates')
        done.wait(3)

    monkeypatch.setattr(tab, '_load_thumbnails', load_thumbnails)
    monkeypatch.setattr(tab, '_load_timestamps', load_dates)
    payloads = {
        'universe': {'universeId': 7},
        'games?universeIds=7': {'data': [{'rootPlaceId': 1}]},
        'places?limit=100': {'data': [{'id': 1, 'name': 'Lobby'}]},
    }

    def get(url: str, **_kwargs: object) -> SimpleNamespace:
        payload = next(value for end, value in payloads.items() if url.endswith(end))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

    monkeypatch.setattr(tab, '_get', get)
    tab.search(threading.Event())
    done.wait(3)
    assert sorted(loaded) == ['dates', 'thumbnails']


def test_signed_out_users_still_get_place_names(
    tab: _Tab, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_out(monkeypatch)

    def public_name(_place_id: str, cookie: str) -> str:
        return f'Public{cookie}'

    monkeypatch.setattr(tab, '_resolve_place_name', public_name)
    names: list[str] = []
    tab.place_name('5', names.append)
    assert _wait_for(lambda: names == ['Public'])


#
# Joining
#


def test_joining_a_subplace_does_not_wait_for_roblox(
    tab: _Tab, monkeypatch: pytest.MonkeyPatch
) -> None:
    answered = threading.Event()
    launched: list[str] = []

    def slow_root_join(*_args: object) -> bool:
        assert answered.wait(5)
        return True

    monkeypatch.setattr(module, '_get_roblosecurity', Mock(return_value='cookie'))
    monkeypatch.setattr(tab, '_join_root', slow_root_join)

    def launch(target: str) -> bool:
        launched.append(target)
        return True

    monkeypatch.setattr(tab, '_launch_roblox_uri', launch)

    # Were the window waiting, this would answer too late
    threading.Timer(1.0, answered.set).start()
    started = time.monotonic()
    tab.join(5)
    tab.join(6)
    assert time.monotonic() - started < 0.5
    assert launched == []

    assert _wait_for(lambda: bool(launched))
    assert launched == ['roblox://experiences/start?placeId=5']

    # Once it launched, another place can be joined
    assert _wait_for(lambda: not tab.joining())
    tab.join(6)
    assert _wait_for(lambda: len(launched) == 2 and not tab.joining())


def test_a_new_instance_is_launched_with_a_ticket(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = new_tab()
    closed: list[bool] = []
    launched: list[str] = []
    rando = SimpleNamespace(
        account_switched=True,
        is_multi_instance_enabled=lambda: True,
        close_singleton_event=lambda: closed.append(True),
        selected_launch_account_cookie=lambda: None,
    )
    monkeypatch.setattr(tab, '_rando_tab', rando)
    monkeypatch.setattr(module, 'is_roblox_running', lambda: True)
    monkeypatch.setattr(module, '_get_roblosecurity', Mock(return_value='cookie'))
    monkeypatch.setattr(tab, '_join_root', Mock(return_value=True))
    monkeypatch.setattr(tab, '_launch_roblox_uri', launched.append)
    monkeypatch.setattr(rando_stuff_tab, 'get_auth_ticket', Mock(return_value='the-ticket'))

    tab.join(5)

    assert _wait_for(lambda: bool(launched) and not tab.joining())
    assert closed == [True]
    assert 'the-ticket' in launched[0]


#
# Settings and the sidebar
#


@pytest.mark.parametrize('content', ['{"favorites": ["7"', '[]'])
def test_searching_keeps_an_unreadable_settings_file(
    content: str, settings: Path, new_tab: Callable[[], _Tab]
) -> None:
    settings.write_text(content)
    tab = new_tab()
    tab.add_recent_place_id('5')
    tab.add_recent_place_id('6')

    assert json.loads(settings.read_text())['recent_ids'] == ['6', '5']
    kept = [path for path in settings.parent.iterdir() if path != settings]
    assert [path.read_text() for path in kept] == [content]


def _deny_reads(monkeypatch: pytest.MonkeyPatch, path: Path) -> Callable[[], None]:
    """Refuse to read one file, as when another program has it locked."""
    read, denied = _Tab.read_settings, [True]

    def read_settings(wanted: Path) -> tuple[list[str], list[str], dict[str, str]]:
        if wanted == path and denied:
            raise PermissionError(13, 'locked')
        return read(wanted)

    monkeypatch.setattr(_Tab, '_read_settings_file', staticmethod(read_settings))
    return denied.clear


@pytest.mark.parametrize('legacy', [False, True])
def test_settings_locked_for_a_moment_are_kept_with_the_new_ones(
    legacy: bool, settings: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = settings.with_name('legacy.json') if legacy else settings
    content = json.dumps(
        {'recent_ids': ['1', '2'], 'favorites': ['3', '4'], 'custom_names': {'1': 'One'}}
    )
    locked.write_text(content)
    allow_reads = _deny_reads(monkeypatch, locked)
    tab = new_tab()
    assert tab.sidebar_names() == []

    # The file is still good, so nothing may replace, move or hide it
    tab.add_recent_place_id('2')
    assert tab.recent_ids == ['2']
    assert locked.read_text() == content
    assert list(settings.parent.iterdir()) == [locked]

    allow_reads()
    tab.PlaceID_search.setText('4')
    tab.on_favorite_clicked()
    assert json.loads(settings.read_text()) == {
        'recent_ids': ['2', '1'],
        'favorites': ['4', '3'],
        'custom_names': {'1': 'One'},
    }
    assert set(settings.parent.iterdir()) == {settings, locked}
    assert 'One' in tab.sidebar_names()


@pytest.mark.parametrize('legacy', [False, True])
def test_an_unreadable_settings_file_is_explained_once(
    legacy: bool, settings: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    unreadable = settings
    if legacy:
        unreadable = settings.parent / 'subplace' / 'old.json'
        unreadable.parent.mkdir()
        monkeypatch.setattr(module, '_legacy_settings_path', lambda: unreadable)
    unreadable.write_text('{"favorites": ["7"')

    tab = new_tab()
    assert tab.notices() == []
    tab.show()
    (notice,) = tab.notices()
    assert unreadable.name in notice
    assert str(unreadable.parent) in notice
    assert '"7"' not in notice

    reopened = new_tab()
    reopened.show()
    assert reopened.notices() == []


def _choose_in_menus(monkeypatch: pytest.MonkeyPatch, index: int) -> None:
    class Menu(QMenu):
        def exec(  # pyright: ignore[reportIncompatibleMethodOverride]
            self, *_args: object, **_kwargs: object
        ) -> QAction:
            return self.actions()[index]

    monkeypatch.setattr(module, 'QMenu', Menu)


@pytest.fixture
def favorite_tab(settings: Path, new_tab: Callable[[], _Tab]) -> _Tab:
    """A tab where place 5 is a recent and a favorite."""
    names = {'5': 'Old', '6': 'Other'}
    settings.write_text(
        json.dumps({'recent_ids': ['5', '6'], 'favorites': ['5'], 'custom_names': names})
    )
    return new_tab()


def test_renaming_a_place_renames_all_its_buttons(
    favorite_tab: _Tab, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert favorite_tab.sidebar_names() == ['Old', 'Other', 'Old']
    monkeypatch.setattr(QInputDialog, 'getText', Mock(return_value=('New', True)))
    _choose_in_menus(monkeypatch, 0)
    favorite_tab.open_menu('5')
    assert favorite_tab.sidebar_names() == ['New', 'Other', 'New']


def test_removing_a_favorite_updates_the_favorite_button(
    favorite_tab: _Tab, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_favorite = favorite_tab.favorite_btn.text()
    favorite_tab.PlaceID_search.setText('5')
    assert favorite_tab.favorite_btn.text() != not_favorite

    _choose_in_menus(monkeypatch, 2)
    favorite_tab.open_menu('5')
    assert favorite_tab.favorites == []
    assert favorite_tab.favorite_btn.text() == not_favorite
