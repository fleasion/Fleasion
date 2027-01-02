from __future__ import annotations

# These tests drive the dialog's own handlers.
# pyright: reportPrivateUsage=false

import os
import threading
import time
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QWidget

from fleasion.gui import subplace_joiner_tab, subplace_library
from fleasion.gui.subplace_library import LibraryActions, LibraryDialog
from fleasion.utils import playtime

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path


class _Library:
    def __init__(self, tracker: playtime.Playtime) -> None:
        self.tracker = tracker
        self.lookups: list[str] = []
        self.callbacks: dict[str, Callable[[str], None]] = {}
        self.removed: list[list[str]] = []
        self.opened: list[str] = []
        self.parent = QWidget()
        self.actions = LibraryActions(
            listed=list,
            favorites=['3'],
            name_of=self._name_of,
            on_open=self.opened.append,
            on_add=self._add,
            on_remove=self.removed.append,
        )

    def _name_of(self, place_id: str, callback: Callable[[str], None]) -> None:
        self.lookups.append(place_id)
        self.callbacks[place_id] = callback

    def _add(self, text: str) -> str:
        if not text.isdigit():
            return ''
        self.tracker.add(text)
        return text


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Library]:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(playtime, 'CONFIG_DIR', tmp_path)
    tracker = playtime.Playtime()
    monkeypatch.setattr(subplace_library, 'PLAYTIME', tracker)
    games = tracker._load()
    for place in range(1, 21):
        games[f'u{place}'] = playtime.Game(places=[str(place)], seconds=place * 60.0, last=1.0)
    library = _Library(tracker)
    yield library
    library.parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _select(dialog: LibraryDialog, place_id: str) -> None:
    for row in range(dialog._table.rowCount()):
        if dialog._item(row, 0).data(subplace_library._ID) == place_id:
            dialog._table.selectRow(row)
            return
    pytest.fail(f'{place_id} is not listed')


def _answer(monkeypatch: pytest.MonkeyPatch, button: QMessageBox.StandardButton) -> None:
    def question(*_args: object) -> QMessageBox.StandardButton:
        return button

    monkeypatch.setattr(QMessageBox, 'question', question)


def test_selection_follows_its_game(library: _Library) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    _select(dialog, '15')
    library.tracker.add('999')
    dialog._refresh()
    assert dialog._selected() == '15'

    # Merged into another game's row
    library.tracker.link(['4', '15'])
    dialog._refresh()
    assert dialog._selected() in {'4', '15'}
    assert len(dialog._table.selectionModel().selectedRows()) == 1


def test_remove_asks_first_and_leaves_nothing_selected(
    library: _Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    _select(dialog, '15')
    _answer(monkeypatch, QMessageBox.StandardButton.No)
    dialog._remove()
    assert library.removed == []
    assert dialog._selected() == '15'

    _answer(monkeypatch, QMessageBox.StandardButton.Yes)
    dialog._remove()
    assert library.removed == [['15']]
    assert not dialog._selected()


def test_names_are_looked_up_once_and_survive_a_reload(library: _Library) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    dialog._reload()
    assert sorted(library.lookups, key=int) == [str(place) for place in range(1, 21)]

    # The rows were rebuilt since the lookup began
    library.callbacks['3']('Obby')
    dialog._reload()
    names = {dialog._item(row, 0).text() for row in range(dialog._table.rowCount())}
    assert '★ Obby' in names


def test_rejected_text_stays_in_the_add_box(library: _Library) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    dialog._new.setText('12345O')
    dialog._add()
    assert dialog._new.text() == '12345O'
    dialog._new.setText('12345')
    dialog._add()
    assert not dialog._new.text()
    assert dialog._table.rowCount() == 21


def test_closed_library_is_deleted(library: _Library) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    QTimer.singleShot(0, dialog.reject)
    dialog.exec()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert library.parent.findChildren(LibraryDialog) == []
    # A late name must not raise
    library.callbacks['3']('Obby')


def test_name_lookups_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    tab = subplace_joiner_tab.SubplaceJoinerTab.__new__(subplace_joiner_tab.SubplaceJoinerTab)
    tab._custom_names = {}
    tab._place_name_cache = {}
    lock = threading.Lock()
    done = threading.Semaphore(0)
    running = peak = 0

    def resolve(_place_id: str, _cookie: str) -> str | None:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.01)
        with lock:
            running -= 1
        done.release()
        return None

    monkeypatch.setattr(subplace_joiner_tab, '_wait_for_roblosecurity', lambda: '')
    monkeypatch.setattr(tab, '_resolve_place_name', resolve)
    for place in range(40):
        tab._fetch_place_name(str(place), lambda _name: None)
    for _ in range(40):
        assert done.acquire(timeout=5)
    assert 1 < peak <= 8


def test_search_links_places_that_share_a_name(
    library: _Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subplace_joiner_tab, 'PLAYTIME', library.tracker)
    tab = subplace_joiner_tab.SubplaceJoinerTab.__new__(subplace_joiner_tab.SubplaceJoinerTab)
    QWidget.__init__(tab)
    tab.results_container = QWidget(tab)
    tab._cards = []
    tab.recent_ids = []
    tab._card_by_place_id = {}
    monkeypatch.setattr(tab, 'apply_search_and_sort', lambda: None)
    tab._add_new_cards([('Lobby', None, None, 1, 1), ('Lobby', None, None, 2, 1)])
    assert {'1', '2'} in [set(game['places']) for game in library.tracker.games([])]
    tab.deleteLater()


def test_removing_keeps_favorites_and_searching_restores_the_game(
    library: _Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subplace_joiner_tab, 'PLAYTIME', library.tracker)
    tab = subplace_joiner_tab.SubplaceJoinerTab.__new__(subplace_joiner_tab.SubplaceJoinerTab)
    tab.recent_ids = ['3', '4']
    tab.favorites = ['3']
    monkeypatch.setattr(tab, '_save_settings', lambda: None)
    monkeypatch.setattr(tab, '_rebuild_recent_buttons', lambda: None)

    tab._library_remove(library.tracker.remove('3'))
    assert tab.recent_ids == ['4']
    assert tab.favorites == ['3']
    assert ['3'] not in [game['places'] for game in library.tracker.games(tab.favorites)]

    tab.add_recent_place_id('3')
    (game,) = [game for game in library.tracker.games([]) if game['places'] == ['3']]
    assert game['seconds'] == 180.0


def _visible(dialog: LibraryDialog) -> list[str]:
    table = dialog._table
    return [
        dialog._item(row, 0).text()
        for row in range(table.rowCount())
        if not table.isRowHidden(row)
    ]


def test_added_game_is_selected_and_not_filtered_out(library: _Library) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    dialog._filter.setText('15')
    dialog._new.setText('99999')
    dialog._add()
    assert dialog._selected() == '99999'
    assert '99999' in _visible(dialog)


def test_filter_finds_a_whole_place_id_of_a_named_game(library: _Library) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    for place_id, callback in library.callbacks.items():
        callback(f'Game {chr(64 + int(place_id))}')
    library.tracker.link(['5', '555'])
    dialog._refresh()
    dialog._filter.setText(' 555 ')
    assert _visible(dialog) == ['Game E']
    dialog._filter.setText('55')
    assert _visible(dialog) == []
    dialog._filter.setText('game e')
    assert _visible(dialog) == ['Game E']


def test_favorites_sort_by_name(library: _Library) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    for place_id, callback in library.callbacks.items():
        callback(f'Game {chr(64 + int(place_id))}')
    dialog._table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    assert _visible(dialog)[:4] == ['Game A', 'Game B', '★ Game C', 'Game D']


def test_keys_open_and_remove_the_selected_game(
    library: _Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = LibraryDialog(library.parent, library.actions)
    _answer(monkeypatch, QMessageBox.StandardButton.Yes)
    dialog.show()
    dialog.activateWindow()
    dialog._table.setFocus()
    QApplication.processEvents()
    _select(dialog, '15')
    QTest.keyClick(dialog._table, Qt.Key.Key_Delete)
    assert library.removed == [['15']]
    _select(dialog, '7')
    QTest.keyClick(dialog._table, Qt.Key.Key_Return)
    assert library.opened == ['7']


def test_new_favorite_restores_a_removed_game(
    library: _Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subplace_joiner_tab, 'PLAYTIME', library.tracker)
    tab = subplace_joiner_tab.SubplaceJoinerTab.__new__(subplace_joiner_tab.SubplaceJoinerTab)
    QWidget.__init__(tab)
    tab.PlaceID_search = QLineEdit('4', tab)
    tab.favorites = []
    for name in ('_save_settings', '_rebuild_favorite_buttons', '_update_favorite_btn'):
        monkeypatch.setattr(tab, name, lambda: None)
    library.tracker.remove('4')
    tab.on_favorite_clicked()
    assert ['4'] in [game['places'] for game in library.tracker.games(tab.favorites)]
    tab.deleteLater()
