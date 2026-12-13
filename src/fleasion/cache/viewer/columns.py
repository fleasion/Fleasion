"""The cache viewer's table columns, and the menus that pick which show and which search matches."""

from __future__ import annotations

from enum import IntEnum
from typing import TYPE_CHECKING, Final, overload, override

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from fleasion.localization import tr
from fleasion.widgets.menu_items import sync_widget_menu_surface
from fleasion.widgets.spacing import GAP, PANEL_MARGINS

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping

    from PySide6.QtGui import QMouseEvent

type _ResolvedScraperColumn = tuple[str, str, bool, int]
type _SearchColumn = tuple[str, bool]
type _ResolvedSearchColumn = tuple[str, str, bool]


COL_TOGGLE_WIDTH = 14
"""The counter column's narrowest width, which it widens from to fit the row count."""


class Column(IntEnum):
    """A column of the assets table, by its index.

    The counter comes first and is always shown, fixed in width and never
    sorted. The data columns after it can be shown, hidden and resized, and
    settings name each by its `key`.
    """

    COUNTER = 0
    """The row number, with the column menu's toggle in its header."""

    HASH_NAME = 1
    """The asset's resolved name, or its hash. Its item carries the asset record."""

    CREATOR = 2
    """Who made the asset."""

    ASSET_ID = 3
    """The asset's ID."""

    TYPE = 4
    """The asset's type, or what its payload holds instead."""

    SIZE = 5
    """The cached size."""

    CACHED_AT = 6
    """When the asset was cached."""

    UPDATED_AT = 7
    """When Roblox last updated the asset."""

    CREATED_AT = 8
    """When the asset was made."""

    URL = 9
    """Where the asset was downloaded from."""

    @property
    def key(self) -> str:
        """The column's name in settings, such as ``hash_name``."""
        return '_toggle' if self is Column.COUNTER else self.name.lower()


DATA_COLUMNS: Final = tuple(column for column in Column if column is not Column.COUNTER)
"""The columns after the counter, which the user can show, hide and resize."""

DEFAULT_WIDTHS: Final[Mapping[Column, int]] = {
    Column.HASH_NAME: 200,
    Column.CREATOR: 120,
    Column.ASSET_ID: 100,
    Column.TYPE: 120,
    Column.SIZE: 70,
    Column.CACHED_AT: 135,
    Column.UPDATED_AT: 180,
    Column.CREATED_AT: 180,
    Column.URL: 300,
}
"""Each data column's width until the user resizes it."""

HIDDEN_BY_DEFAULT: Final = frozenset(
    {Column.CREATOR, Column.UPDATED_AT, Column.CREATED_AT, Column.URL}
)
"""The data columns hidden until the user shows them."""


def scraper_columns() -> list[_ResolvedScraperColumn]:
    labels = {
        Column.HASH_NAME: tr('cache.scraper.column.hash_name'),
        Column.CREATOR: tr('cache.scraper.column.creator'),
        Column.ASSET_ID: tr('cache.scraper.column.asset_id'),
        Column.TYPE: tr('cache.scraper.column.type'),
        Column.SIZE: tr('cache.scraper.column.size'),
        Column.CACHED_AT: tr('cache.scraper.column.cached_at'),
        Column.UPDATED_AT: tr('cache.scraper.column.updated_at'),
        Column.CREATED_AT: tr('cache.scraper.column.created_at'),
        Column.URL: tr('cache.scraper.column.url'),
    }
    return [
        (column.key, labels[column], column not in HIDDEN_BY_DEFAULT, DEFAULT_WIDTHS[column])
        for column in DATA_COLUMNS
    ]


class _LazyScraperColumns:
    """Compatibility view that resolves translated labels when accessed."""

    def __iter__(self) -> Iterator[_ResolvedScraperColumn]:
        return iter(scraper_columns())

    def __len__(self) -> int:
        return len(DATA_COLUMNS)

    @overload
    def __getitem__(self, index: int) -> _ResolvedScraperColumn: ...

    @overload
    def __getitem__(self, index: slice) -> list[_ResolvedScraperColumn]: ...

    def __getitem__(
        self, index: int | slice
    ) -> _ResolvedScraperColumn | list[_ResolvedScraperColumn]:
        return scraper_columns()[index]


SCRAPER_COLUMNS = _LazyScraperColumns()


SEARCH_COLUMN_META: list[_SearchColumn] = [
    # (key, default_active)
    ('id', True),
    ('type', True),
    ('name', True),
    ('creator', True),
    ('hash', True),
    ('cached_at', True),
    ('updated_at', False),
    ('created_at', False),
    ('url', False),
]


def search_columns() -> list[_ResolvedSearchColumn]:
    labels = {
        'id': tr('cache.search.column.asset_id'),
        'type': tr('cache.search.column.type'),
        'name': tr('cache.search.column.name'),
        'creator': tr('cache.search.column.creator'),
        'hash': tr('cache.search.column.hash'),
        'cached_at': tr('cache.search.column.cached_at'),
        'updated_at': tr('cache.search.column.updated_at'),
        'created_at': tr('cache.search.column.created_at'),
        'url': tr('cache.search.column.url'),
    }
    return [(key, labels[key], default) for key, default in SEARCH_COLUMN_META]


ALL_SEARCH_COL_KEYS: frozenset[str] = frozenset(k for k, _default in SEARCH_COLUMN_META)
DEFAULT_SEARCH_COL_KEYS: frozenset[str] = frozenset(
    k for k, default in SEARCH_COLUMN_META if default
)


class ColumnFilterPopup(QMenu):
    """Simple popup to pick which fields are included in the text search."""

    cols_changed = Signal(set)

    def __init__(
        self, parent: QWidget | None = None, active_cols: Collection[str] | None = None
    ) -> None:
        super().__init__(parent)
        self.active_cols = (
            set(active_cols) if active_cols is not None else set(DEFAULT_SEARCH_COL_KEYS)
        )

        container = QWidget()
        container.setObjectName('ColContainer')
        self._container = container
        self._sync_surface_stylesheet()
        self.aboutToShow.connect(self._sync_surface_stylesheet)
        vbox = QVBoxLayout(container)
        vbox.setContentsMargins(*PANEL_MARGINS)
        vbox.setSpacing(GAP)

        self.checkboxes: dict[str, QCheckBox] = {}
        for key, label, _default in search_columns():
            cb = QCheckBox(label)
            cb.setChecked(key in self.active_cols)

            def on_state_changed(state: int, key_: str = key) -> None:
                self._on_toggle(key_, bool(state))

            cb.stateChanged.connect(on_state_changed)
            self.checkboxes[key] = cb
            vbox.addWidget(cb)

        btn_row = QHBoxLayout()
        all_btn = QPushButton(tr('ui.cache.cache_viewer.all'))
        all_btn.clicked.connect(self._select_all)
        none_btn = QPushButton(tr('ui.cache.cache_viewer.none'))
        none_btn.clicked.connect(self._select_none)
        btn_row.addWidget(all_btn)
        btn_row.addWidget(none_btn)
        vbox.addLayout(btn_row)

        wa = QWidgetAction(self)
        wa.setDefaultWidget(container)
        self.addAction(wa)

    def _sync_surface_stylesheet(self) -> None:
        sync_widget_menu_surface(self, self._container, checkbox_padding='2px 4px')

    def _on_toggle(self, key: str, checked: bool) -> None:
        if checked:
            self.active_cols.add(key)
        else:
            self.active_cols.discard(key)
        self.cols_changed.emit(set(self.active_cols))

    def _select_all(self) -> None:
        self.active_cols = set(ALL_SEARCH_COL_KEYS)
        for cb in self.checkboxes.values():
            with QSignalBlocker(cb):
                cb.setChecked(True)
        self.cols_changed.emit(set(self.active_cols))

    def _select_none(self) -> None:
        self.active_cols.clear()
        for cb in self.checkboxes.values():
            with QSignalBlocker(cb):
                cb.setChecked(False)
        self.cols_changed.emit(set(self.active_cols))


class ColumnVisibilityMenu(QMenu):
    """
    A non-closing QMenu that lets the user toggle which Scraper columns are
    visible.  Styled identically to the ObjViewer options menu (native Qt
    checkable actions).  The menu only closes when the user clicks outside it.
    """

    visibility_changed = Signal(dict)  # {col_key: bool}

    def __init__(self, column_visibility: dict[str, bool], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._col_visibility = dict(column_visibility)
        self._actions: dict[str, QAction] = {}
        self._building = True

        for key, label, _default, _w in scraper_columns():
            action = QAction(label, self)
            action.setCheckable(True)
            action.setChecked(self._col_visibility.get(key, True))

            def on_toggled(checked: bool, key_: str = key) -> None:
                self._on_toggled(key_, checked)

            action.toggled.connect(on_toggled)
            self.addAction(action)
            self._actions[key] = action

        self._building = False

    # Prevent the menu from closing when the user clicks a checkable item.
    # It will still close on Escape or clicking outside.
    @override
    def mouseReleaseEvent(self, a0: QMouseEvent | None) -> None:
        if a0 is None:
            return
        if a0.button() != Qt.MouseButton.LeftButton:
            a0.ignore()
            return
        action = self.actionAt(a0.position().toPoint())
        if action and action.isCheckable():
            action.toggle()  # manually toggle without closing
            return
        super().mouseReleaseEvent(a0)

    def _on_toggled(self, key: str, checked: bool) -> None:
        if self._building:
            return

        self._col_visibility[key] = checked

        # Enforce: at least one column must remain visible
        any_visible = any(self._col_visibility.values())
        if not any_visible:
            # Revert this action and restore Hash/Name
            self._building = True
            self._col_visibility[key] = True
            self._actions[key].setChecked(True)
            self._col_visibility[Column.HASH_NAME.key] = True
            self._actions[Column.HASH_NAME.key].setChecked(True)
            self._building = False

        self.visibility_changed.emit(dict(self._col_visibility))

    def update_from(self, col_visibility: dict[str, bool]) -> None:
        """Sync action states from an external dict (e.g. after config load)."""
        self._building = True
        for key, action in self._actions.items():
            action.setChecked(col_visibility.get(key, True))
        self._col_visibility = dict(col_visibility)
        self._building = False
