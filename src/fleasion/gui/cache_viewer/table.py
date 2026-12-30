"""The table of cached assets: its columns, and the rows that show them."""

from __future__ import annotations

import contextlib
import sys
from typing import TYPE_CHECKING, Final, cast

from PySide6.QtCore import QPoint, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

from fleasion.cache.asset_types import record_type_label
from fleasion.cache.preview.content import format_size
from fleasion.cache.records import asset_key, format_table_timestamp
from fleasion.localization import tr
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.widgets.table_items import NumericSortItem

from .columns import (
    COL_TOGGLE_WIDTH,
    DATA_COLUMNS,
    DEFAULT_WIDTHS,
    HIDDEN_BY_DEFAULT,
    Column,
    ColumnVisibilityMenu,
    scraper_columns,
)
from .rows import (
    Drawn,
    RecordItem,
    RowNumberDelegate,
    TimestampDelegate,
    number_item,
    timestamp_item,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Iterable, Sequence

    from PySide6.QtWidgets import QWidget

    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.names import NameResolver
    from fleasion.cache.records import AssetKey, AssetRecord, ResolvedAssetInfo
    from fleasion.config.settings import Layout

_RESOLVED_COLUMNS: Final = (
    Column.HASH_NAME,
    Column.CREATOR,
    Column.UPDATED_AT,
    Column.CREATED_AT,
)
"""The columns that show what the name resolver finds."""

_FILL_BATCH: Final = 32
"""How many rows are filled between turns of the event loop."""

_NEARBY_ROWS: Final = 50
"""How many rows out of view, at least, count as near it."""


class AssetTable(QTableWidget):
    """Lists assets, changing only the rows that differ from those already shown.

    Rows show what the cache and the name resolver know when they are drawn.
    Both keep changing the same records, so each row remembers what it was
    drawn from.
    """

    rows_changed = Signal()
    """Emitted after rows are added, removed, redrawn or sorted."""

    columns_changed = Signal()
    """Emitted after the user shows, hides or resizes a column."""

    def __init__(
        self,
        cache_manager: CacheManager,
        names: NameResolver,
        *,
        layout: Layout | None = None,
        show_names: bool = True,
        show_creator_ids: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cache = cache_manager
        self._names = names
        self._layout = layout
        self._show_names = show_names
        self._show_creator_ids = show_creator_ids

        self.picked: AssetKey | None = None
        """The asset the user picked, which is made current again if it was unlisted for a while."""

        # The rows of each asset ID, as two types can share one
        self._rows: dict[str, list[int]] = {}
        self._editing = False

        # Columns, where a width of None is the default one
        self._visibility = self._load_visibility()
        self._widths = self._load_widths()
        self._column_menu: ColumnVisibilityMenu | None = None

        # The sort, newest first until a header is clicked
        self._sort_column = Column.CACHED_AT
        self._sort_order = Qt.SortOrder.DescendingOrder

        self._setup()

    def _setup(self) -> None:
        self.setObjectName('ScraperAssetsTable')
        self.setColumnCount(len(Column))
        self.setHorizontalHeaderLabels(
            ['▼'] + [label for _key, label, _visible, _width in scraper_columns()]
        )
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        # The counter column numbers the rows
        self.verticalHeader().hide()
        self.setItemDelegateForColumn(Column.COUNTER, RowNumberDelegate(self))
        self.setItemDelegateForColumn(Column.CACHED_AT, TimestampDelegate(self))
        self.currentCellChanged.connect(self._keep_off_counter)

        header = self.horizontalHeader()
        header.setSectionResizeMode(Column.COUNTER, QHeaderView.ResizeMode.Fixed)
        self.setColumnWidth(Column.COUNTER, COL_TOGGLE_WIDTH)
        for column in DATA_COLUMNS:
            self.setColumnWidth(column, self._widths.get(column.key) or DEFAULT_WIDTHS[column])
        self._apply_visibility()

        # The sort, which every change of the rows applies again
        header.setSortIndicator(self._sort_column, self._sort_order)

        # A third click on a header clears its sort, which goes back to the newest
        # first. Cached At starts with that order, so each click on it does something
        header.setSortIndicatorClearable(True)
        self.model().setHeaderData(
            Column.CACHED_AT,
            Qt.Orientation.Horizontal,
            Qt.SortOrder.DescendingOrder,
            Qt.ItemDataRole.InitialSortOrderRole,
        )
        header.sortIndicatorChanged.connect(self._on_sort_changed)
        self.model().layoutChanged.connect(self._on_sorted)

        # The counter's ▼ header, or a right-click on any, opens the column menu
        header.sectionClicked.connect(self._on_header_clicked)
        header.sectionResized.connect(self._on_column_resized)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._on_header_menu_requested)

    # Reading rows

    def record_at(self, row: int) -> AssetRecord | None:
        """The asset a row shows, or None for no row or one not filled yet."""
        item = self.item(row, Column.HASH_NAME)
        return item.record if isinstance(item, RecordItem) else None

    def current_record(self) -> AssetRecord | None:
        """The asset on the current row, or None."""
        return self.record_at(self.currentRow())

    def selected(self) -> list[tuple[str, AssetRecord]]:
        """The name shown for each selected asset, and its record, top to bottom."""
        rows = sorted(index.row() for index in self.selectionModel().selectedRows())
        items = (self.item(row, Column.HASH_NAME) for row in rows)
        return [
            (item.text() or tr('app.common.unknown'), item.record)
            for item in items
            if isinstance(item, RecordItem)
        ]

    def nearby_records(self) -> list[AssetRecord]:
        """The assets in view, and some above and below for the user to scroll to."""
        top = max(0, self.rowAt(0))
        bottom = self.rowAt(max(0, self.viewport().height() - 1))
        if bottom < 0:
            bottom = self.rowCount() - 1
        margin = max(_NEARBY_ROWS, 2 * (bottom - top + 1))
        rows = range(max(0, top - margin), min(self.rowCount(), bottom + margin + 1))
        return [record for row in rows if (record := self.record_at(row)) is not None]

    def _row_of(self, key: AssetKey) -> int | None:
        """The row an asset is on, or None if it is not listed."""
        asset_id, _type = key
        for row in self._rows.get(asset_id, ()):
            record = self.record_at(row)
            if record is not None and asset_key(record) == key:
                return row
        return None

    # Changing rows

    @contextlib.contextmanager
    def _edit_rows(self) -> Generator[None]:
        """Change rows without signals, repaints or sorting, then sort and index them once.

        An edit within another leaves that to the outer one.
        """
        if self._editing:
            yield
            return
        self._editing = True
        signal_blocker = QSignalBlocker(self)
        self.setUpdatesEnabled(False)
        self.setSortingEnabled(False)
        try:
            yield
        finally:
            self.setSortingEnabled(True)
            self.setUpdatesEnabled(True)
            signal_blocker.unblock()
            self._editing = False
            self._on_sorted()

    def fill(self, assets: Sequence[AssetRecord]) -> Generator[None]:
        """Fill the table from nothing, in small batches while other tabs and input advance."""
        anchor = self._scroll_anchor()
        with self._edit_rows():
            # The old rows go before the new ones take memory
            self.setRowCount(0)
            self.setRowCount(len(assets))
            for row, asset in enumerate(assets):
                self._fill_row(row, asset)
                if row % _FILL_BATCH == _FILL_BATCH - 1 and row < len(assets) - 1:
                    yield

        # Names that resolved meanwhile found no rows to show on
        self.show_resolved()
        self._settle(anchor)

    def update_rows(self, assets: Iterable[AssetRecord]) -> bool:
        """Add, redraw and remove only the rows that differ from these assets.

        Returns
        -------
        bool
            False, with nothing changed, if the table was only partly filled.
        """
        shown: dict[AssetKey, tuple[int, RecordItem]] = {}
        for row in range(self.rowCount()):
            item = self.item(row, Column.HASH_NAME)
            if not isinstance(item, RecordItem):
                return False
            shown[asset_key(item.record)] = (row, item)

        added: list[AssetRecord] = []
        outdated: list[tuple[int, AssetRecord]] = []
        for asset in assets:
            row, item = shown.pop(asset_key(asset), (-1, None))
            if item is None:
                added.append(asset)
            elif item.record is not asset or item.drawn != self._drawn_from(asset):
                outdated.append((row, asset))
        removed = sorted((row for row, _item in shown.values()), reverse=True)
        if not (added or outdated or removed):
            return True

        anchor = self._scroll_anchor()
        with self._edit_rows():
            for row, asset in outdated:
                self._fill_row(row, asset)
            for row in removed:
                self.removeRow(row)
            self.model().insertRows(0, len(added))
            for row, asset in enumerate(added):
                self._fill_row(row, asset)

            # Qt moves on to a neighbour when the current row goes, which nobody picked
            current = self.current_record()
            if current is not None and asset_key(current) != self.picked:
                self.selectionModel().clearCurrentIndex()
        self._settle(anchor)
        return True

    def redraw(self, assets: Iterable[AssetRecord]) -> None:
        """Redraw the rows of some assets that no longer show what the cache holds."""
        outdated: list[tuple[int, AssetRecord]] = []
        for asset in assets:
            key = asset_key(asset)
            row = self._row_of(key)
            item = self.item(row, Column.HASH_NAME) if row is not None else None
            if row is None or not isinstance(item, RecordItem):
                continue

            # The cache may have stored the asset again since the row was filled
            record = cast('AssetRecord', self._cache.get_asset_info(*key) or item.record)
            if item.record is not record or item.drawn != self._drawn_from(record):
                outdated.append((row, record))
        if not outdated:
            return
        with self._edit_rows():
            for row, record in outdated:
                self._fill_row(row, record)

    def show_resolved(
        self,
        asset_ids: Iterable[str] | None = None,
        columns: Collection[Column] = _RESOLVED_COLUMNS,
    ) -> None:
        """Show what the name resolver knows by now of some assets, or of all of them."""
        rows = (
            range(self.rowCount())
            if asset_ids is None
            else [row for asset_id in asset_ids for row in self._rows.get(asset_id, ())]
        )
        changes: list[tuple[QTableWidgetItem, str]] = []
        for row in rows:
            record = self.record_at(row)
            if record is None:
                continue
            texts = self._resolved_texts(self._names.info_of(record))
            for column in columns:
                item = self.item(row, column)
                if item is not None and item.text() != texts[column]:
                    changes.append((item, texts[column]))
        if not changes:
            return
        with self._edit_rows():
            for item, text in changes:
                item.setText(text)

    def set_show_names(self, *, enabled: bool) -> None:
        """Show resolved names instead of hashes."""
        self._show_names = enabled
        self.show_resolved(columns=(Column.HASH_NAME,))

    def set_show_creator_ids(self, *, enabled: bool) -> None:
        """Show creators' IDs instead of their names."""
        self._show_creator_ids = enabled
        self.show_resolved(columns=(Column.CREATOR,))

    def _on_sorted(self, *_args: object) -> None:
        """Note which rows each asset is on, after they change or are sorted."""
        if self._editing:
            return
        self._rows = {}
        for row in range(self.rowCount()):
            record = self.record_at(row)
            if record is not None:
                self._rows.setdefault(record['id'], []).append(row)
        self._names.listed = frozenset(self._rows)
        self.rows_changed.emit()

    def _settle(self, anchor: AssetKey | None) -> None:
        """Put the current row, the view and the counter right, once the rows changed."""
        self._fit_counter()
        if self.picked is not None and self.currentRow() < 0:
            row = self._row_of(self.picked)
            if row is not None:
                with QSignalBlocker(self):
                    self.selectRow(row)

        # New rows never push away the ones being looked at, except at the very top
        if anchor is None:
            self.verticalScrollBar().setValue(0)
        elif (row := self._row_of(anchor)) is not None:
            self.scrollTo(self.model().index(row, 0), QTableWidget.ScrollHint.PositionAtTop)

    def _scroll_anchor(self) -> AssetKey | None:
        """The asset at the top of the view, or None when scrolled to the very top."""
        if self.verticalScrollBar().value() == 0:
            return None
        record = self.record_at(self.rowAt(0))
        return asset_key(record) if record is not None else None

    # Drawing rows

    def _fill_row(self, row: int, asset: AssetRecord) -> None:
        """Show an asset on a row, in place of any it showed."""
        texts = self._resolved_texts(self._names.info_of(asset))
        drawn = self._drawn_from(asset)
        type_name = QTableWidgetItem(record_type_label(asset))
        type_name.setToolTip(type_name.text())
        items = {
            Column.COUNTER: number_item(),
            Column.HASH_NAME: RecordItem(texts.pop(Column.HASH_NAME), asset, drawn),
            Column.ASSET_ID: QTableWidgetItem(asset['id']),
            Column.TYPE: type_name,
            Column.SIZE: NumericSortItem(drawn.size, format_size(drawn.size)),
            Column.CACHED_AT: timestamp_item(drawn.cached_at),
            Column.URL: QTableWidgetItem(asset.get('url', '')),
            **{column: QTableWidgetItem(text) for column, text in texts.items()},
        }
        for column, item in items.items():
            self.setItem(row, column, item)

    def _drawn_from(self, asset: AssetRecord) -> Drawn:
        """What a row drawn now would show of the parts of a record that change in place."""
        size = asset.get('raw_size', asset.get('size', 0))
        if asset['type'] == AssetType.TexturePack:
            size = self._texture_pack_size(asset['id']) or size
        return Drawn(asset.get('cached_at', ''), asset.get('content', ''), size)

    def _texture_pack_size(self, asset_id: str) -> int:
        """The size of a texture pack's captured KTX2 files, as its own XML is tiny."""
        size = 0
        with contextlib.suppress(OSError):
            files = self._cache.get_texturepack_slot_pack_paths(asset_id) or [
                self._cache.get_texturepack_slot_path(asset_id, slot) for slot in (0, 1, 2)
            ]
            for file in files:
                # A slot may not be captured
                with contextlib.suppress(FileNotFoundError):
                    size += file.stat().st_size
        return size

    def _resolved_texts(self, info: ResolvedAssetInfo) -> dict[Column, str]:
        """What the resolved columns show for what is known of an asset."""
        name = info.get('resolved_name')
        creator_name = info.get('creator_name')
        creator_id = info.get('creator_id')
        creator_id = '' if creator_id is None else str(creator_id)
        return {
            Column.HASH_NAME: name if self._show_names and name else info.get('hash', ''),
            Column.CREATOR: (creator_id or creator_name or '')
            if self._show_creator_ids
            else (creator_id if creator_name is None else creator_name),
            Column.UPDATED_AT: format_table_timestamp(info.get('updated_at')),
            Column.CREATED_AT: format_table_timestamp(info.get('created_at')),
        }

    # Sorting

    def _on_sort_changed(self, section: int, order: Qt.SortOrder) -> None:
        """Remember the sort, or replace one that has no column to sort by."""
        if section == Column.COUNTER:
            # Its header opens the column menu
            self.sortByColumn(self._sort_column, self._sort_order)
        elif section < 0:
            self.sortByColumn(Column.CACHED_AT, Qt.SortOrder.DescendingOrder)
        else:
            self._sort_column = Column(section)
            self._sort_order = order

    # Columns

    def _load_visibility(self) -> dict[str, bool]:
        """Whether each data column shows, by its key, from the saved layout."""
        visibility = {column.key: column not in HIDDEN_BY_DEFAULT for column in DATA_COLUMNS}
        if self._layout is not None:
            saved = self._layout.scraper_column_visibility
            visibility.update({key: shown for key, shown in saved.items() if key in visibility})

        # A table needs a column to show
        if not any(visibility.values()):
            visibility[Column.HASH_NAME.key] = True
        return visibility

    def _load_widths(self) -> dict[str, int | None]:
        if self._layout is None:
            return {column.key: None for column in DATA_COLUMNS}
        saved = self._layout.scraper_column_widths
        return {column.key: saved.get(column.key) for column in DATA_COLUMNS}

    def _save_columns(self) -> None:
        if self._layout is None:
            return
        self._layout.scraper_column_visibility = self._visibility
        self._layout.scraper_column_widths = {
            key: width for key, width in self._widths.items() if width
        }

    def _visible_columns(self) -> list[Column]:
        return [column for column in DATA_COLUMNS if self._visibility[column.key]]

    def _apply_visibility(self) -> None:
        """Show and hide the data columns, the last of which fills the rest of the table."""
        header = self.horizontalHeader()
        visible = self._visible_columns()
        for column in DATA_COLUMNS:
            header.setSectionHidden(column, column not in visible)
        for column in visible:
            header.setSectionResizeMode(
                column,
                QHeaderView.ResizeMode.Stretch
                if column is visible[-1]
                else QHeaderView.ResizeMode.Interactive,
            )

        # A hidden column can't show that the rows are sorted by it
        if self._sort_column not in visible and self._sort_column is not Column.CACHED_AT:
            self.sortByColumn(Column.CACHED_AT, Qt.SortOrder.DescendingOrder)

    def _show_column_menu(self, position: QPoint) -> None:
        """Open the menu that shows and hides columns, which stays open while they are toggled."""
        if self._column_menu is None:
            self._column_menu = ColumnVisibilityMenu(self._visibility, self)
            self._column_menu.visibility_changed.connect(self._on_visibility_changed)
        else:
            self._column_menu.update_from(self._visibility)
        self._column_menu.exec(position)

    def _on_header_menu_requested(self, _position: QPoint) -> None:
        self._show_column_menu(QCursor.pos())

    def _on_visibility_changed(self, visibility: dict[str, bool]) -> None:
        self._visibility = visibility
        self._apply_visibility()
        self._save_columns()
        QTimer.singleShot(0, self.columns_changed.emit)

    def _on_header_clicked(self, section: int) -> None:
        if section == Column.COUNTER:
            header = self.horizontalHeader()
            corner = QPoint(header.sectionPosition(Column.COUNTER), header.height())
            self._show_column_menu(header.mapToGlobal(corner))

    def _on_column_resized(self, section: int, _old_width: int, width: int) -> None:
        """Save a width the user dragged, which the counter and the last column never have."""
        header = self.horizontalHeader()
        if (
            section == Column.COUNTER
            or header.sectionResizeMode(section) == QHeaderView.ResizeMode.Stretch
        ):
            return
        self._widths[Column(section).key] = width
        self._save_columns()
        QTimer.singleShot(0, self.columns_changed.emit)

    def _fit_counter(self) -> None:
        """Make the counter column as wide as the last row's number."""
        metrics = self.fontMetrics()
        padding = 10 if sys.platform == 'darwin' else 7
        widest = max(metrics.horizontalAdvance(text) for text in (str(self.rowCount()), '▼'))
        self.setColumnWidth(Column.COUNTER, max(COL_TOGGLE_WIDTH, widest + padding))

    def wanted_width(self) -> int:
        """The width that shows every column, with the last only as wide as it needs."""
        width = self.columnWidth(Column.COUNTER)
        *others, last = self._visible_columns()
        width += sum(self.columnWidth(column) for column in others)
        if last is Column.URL:
            # A URL fills any width, so only its header label counts
            _key, label, _visible, _width = scraper_columns()[last - 1]
            width += self.horizontalHeader().fontMetrics().horizontalAdvance(label) + 24
        else:
            width += self.sizeHintForColumn(last) + 20
        return width + self.verticalScrollBar().sizeHint().width() + 4

    def _keep_off_counter(
        self, row: int, column: int, _previous_row: int, _previous_column: int
    ) -> None:
        """Move the current cell off the counter, so keyboard selection has one anchor per row."""
        if column == Column.COUNTER and row >= 0:
            with QSignalBlocker(self):
                self.setCurrentCell(row, Column.HASH_NAME)
