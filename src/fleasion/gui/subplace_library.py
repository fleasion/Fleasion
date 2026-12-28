"""Library view of played and saved games for the Subplace Joiner."""

from __future__ import annotations

import time
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, cast, override

from PySide6.QtCore import QModelIndex, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from fleasion.localization import tr
from fleasion.utils.playtime import PLAYTIME, Game, recent_seconds
from fleasion.widgets.table_items import NumericSortItem

if TYPE_CHECKING:
    from collections.abc import Callable

    from PySide6.QtWidgets import QWidget

_ID = Qt.ItemDataRole.UserRole
_PLACES = Qt.ItemDataRole.UserRole + 1
_STAR = '★ '


def _duration(seconds: float) -> str:
    if seconds < 3600:
        return f'{int(seconds) // 60}m'
    # Tenths of an hour, rounded down, with no trailing .0
    return f'{int(seconds // 360) / 10:g}h'


def _when(last: float) -> str:
    if not last:
        return tr('library.never')
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(last))


def _cells(game: Game) -> list[tuple[str, float]]:
    recent = recent_seconds(game)
    return [
        (_duration(recent) if recent else '', recent),
        (_duration(game['seconds']), game['seconds']),
        (_when(game['last']), game['last']),
    ]


class _NameItem(QTableWidgetItem):
    """A game's name, sorted without the star that marks a favorite."""

    @override
    def __lt__(self, other: QTableWidgetItem) -> bool:
        names = (item.text().removeprefix(_STAR).casefold() for item in (self, other))
        return next(names) < next(names)


@dataclass(frozen=True)
class LibraryActions:
    """What the library needs from the Subplace Joiner."""

    listed: Callable[[], list[str]]
    favorites: list[str]
    name_of: Callable[[str, Callable[[str], None]], None]
    on_open: Callable[[str], None]
    # Returns the place added, or an empty string when the text names none
    on_add: Callable[[str], str]
    on_remove: Callable[[list[str]], None]


class LibraryDialog(QDialog):
    """Games with their playtime, sortable by any column."""

    def __init__(self, parent: QWidget, actions: LibraryActions) -> None:
        super().__init__(parent)
        self._actions = actions
        self._names: dict[str, str] = {}
        self._requested: set[str] = set()
        # Closing only hides a dialog, which would leave its timer running
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('library.title'))
        self.resize(680, 440)

        layout = QVBoxLayout(self)
        self._filter = QLineEdit(placeholderText=tr('library.filter'))
        self._filter.textChanged.connect(self._apply_filter)
        layout.addWidget(self._filter)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(
            [
                tr('library.game'),
                tr('library.two_weeks'),
                tr('library.playtime'),
                tr('library.last_played'),
            ]
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().hide()
        header = self._table.horizontalHeader()
        # Every divider follows the mouse, and the last column fills the rest
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        self._table.setColumnWidth(0, 300)
        self._table.setColumnWidth(1, 120)
        self._table.setColumnWidth(2, 100)
        header.setSortIndicator(2, Qt.SortOrder.DescendingOrder)
        self._table.cellDoubleClicked.connect(self._open)
        # Not cellActivated, which a single click emits on some Linux desktops
        for key, slot in (('Return', self._open), ('Enter', self._open), ('Delete', self._remove)):
            shortcut = QShortcut(QKeySequence(key), self._table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(slot)
        layout.addWidget(self._table)

        self._total = QLabel()
        layout.addWidget(self._total)

        row = QHBoxLayout()
        self._new = QLineEdit(placeholderText=tr('library.add_hint'))
        self._new.returnPressed.connect(self._add)
        row.addWidget(self._new, 1)
        for label, slot in (
            (tr('library.add'), self._add),
            (tr('library.open'), self._open),
            (tr('library.remove'), self._remove),
        ):
            button = QPushButton(label, autoDefault=False)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        self._reload()

        timer = QTimer(self)
        timer.timeout.connect(self._refresh)
        timer.start(1_000)

    def _item(self, row: int, column: int) -> QTableWidgetItem:
        # Every cell is filled when its row is made
        return cast('QTableWidgetItem', self._table.item(row, column))

    def _refresh(self) -> None:
        games = {g['places'][0]: g for g in PLAYTIME.games(self._actions.listed())}
        rows = range(self._table.rowCount())
        if games.keys() != {self._item(r, 0).data(_ID) for r in rows}:
            self._reload()
            return
        # Sorting is off while writing, so rows do not move mid-update
        self._table.setSortingEnabled(False)
        for row in rows:
            name = self._item(row, 0)
            game = games[name.data(_ID)]
            name.setData(_PLACES, game['places'])
            for column, (text, key) in enumerate(_cells(game), 1):
                item = cast('NumericSortItem', self._item(row, column))
                item.numeric_val = key
                item.setText(text)
        self._table.setSortingEnabled(True)
        self._show_total(list(games.values()))
        self._apply_filter()

    def _show_total(self, games: list[Game]) -> None:
        total = _duration(sum(g['seconds'] for g in games))
        self._total.setText(tr('library.total', value0=total))

    def _reload(self, select: str = '') -> None:
        games = PLAYTIME.games(self._actions.listed())
        # Rows are refilled in another order, so the selection must follow its game
        selected = select or self._selected()
        chosen: _NameItem | None = None
        self._table.clearSelection()
        self._table.setCurrentIndex(QModelIndex())
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(games))
        for row, game in enumerate(games):
            place_id = game['places'][0]
            star = _STAR if set(game['places']) & set(self._actions.favorites) else ''
            name = _NameItem(star + self._names.get(place_id, place_id))
            name.setData(_ID, place_id)
            name.setData(_PLACES, game['places'])
            if selected in game['places']:
                chosen = name
            self._table.setItem(row, 0, name)
            for column, (text, key) in enumerate(_cells(game), 1):
                self._table.setItem(row, column, NumericSortItem(key, text))
        self._table.setSortingEnabled(True)
        if chosen is not None:
            self._table.selectRow(chosen.row())
        self._show_total(games)
        self._apply_filter()
        self._request_names([game['places'][0] for game in games])

    def _request_names(self, place_ids: list[str]) -> None:
        """Look up each name once, however often the rows are rebuilt."""
        for place_id in place_ids:
            if place_id not in self._requested:
                self._requested.add(place_id)
                self._actions.name_of(place_id, partial(self._set_name, place_id))

    def _set_name(self, place_id: str, name: str) -> None:
        self._names[place_id] = name
        try:
            for row in range(self._table.rowCount()):
                item = self._item(row, 0)
                if item.data(_ID) == place_id:
                    star = _STAR if item.text().startswith(_STAR) else ''
                    item.setText(star + name)
                    break
        except RuntimeError:
            # The library was closed before the name arrived
            pass

    def _apply_filter(self) -> None:
        needle = self._filter.text().strip().casefold()
        for row in range(self._table.rowCount()):
            item = self._item(row, 0)
            # Only a whole place ID, as part of one would match unrelated games
            found = needle in item.text().casefold() or needle in item.data(_PLACES)
            self._table.setRowHidden(row, not found)

    def _selected(self) -> str:
        items = self._table.selectedItems()
        return str(self._item(items[0].row(), 0).data(_ID)) if items else ''

    def _add(self) -> None:
        place_id = self._actions.on_add(self._new.text())
        if not place_id:
            # Keep what was typed, so a mistake can be corrected
            self._new.selectAll()
            return
        self._new.clear()
        # Show the added game, which may be filtered out or far down the list
        self._filter.clear()
        self._reload(place_id)

    def _open(self) -> None:
        if place_id := self._selected():
            self.accept()
            self._actions.on_open(place_id)

    def _remove(self) -> None:
        place_id = self._selected()
        if not place_id:
            return
        name = self._names.get(place_id, place_id)
        answer = QMessageBox.question(
            self,
            tr('library.remove'),
            tr('ui.gui.rando_stuff_tab.remove_value_from_the_list', value0=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._actions.on_remove(PLAYTIME.remove(place_id))
            self._reload()
