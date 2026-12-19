"""The scraper's columns sort up, down, then back to the newest cached first."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fleasion.cache import cache_manager as cache_module
from fleasion.cache.names import NameResolver
from fleasion.gui.cache_viewer.columns import Column
from fleasion.gui.cache_viewer.tab import CacheViewerTab
from fleasion.widgets.sortable_table import NO_SORT_COLUMN

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

# Newest first, as the cache lists them; the first two share a second
_ASSETS = [
    ('1', '2026-12-18T10:00:05.900Z', 20),
    ('2', '2026-12-18T10:00:05.100Z', 40),
    ('3', '2026-12-18T10:00:04.000Z', 10),
    ('4', '2026-12-18T10:00:03.000Z', 30),
]


def _skip_resolver(_resolver: NameResolver) -> None:
    return


def _fill(tab: CacheViewerTab) -> None:
    populate = cast('Callable[[list[dict[str, object]]], None]', getattr(tab, '_populate_table'))
    populate(
        [
            {'id': name, 'hash': f'hash{name}', 'type': 1, 'size': size, 'cached_at': cached_at}
            for name, cached_at, size in _ASSETS
        ]
    )
    # Rows are renumbered on the next turn of the event loop
    QApplication.processEvents()


@pytest.fixture
def tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[CacheViewerTab]:
    if QApplication.instance() is None:
        QApplication([])
    monkeypatch.setattr(cache_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(NameResolver, '_run', _skip_resolver)
    viewer = CacheViewerTab(cache_module.CacheManager())
    viewer.resize(1200, 600)
    viewer.show()
    QApplication.processEvents()
    _fill(viewer)
    yield viewer
    viewer.close()
    viewer.deleteLater()


def _texts(tab: CacheViewerTab, column: Column) -> str:
    items = [tab.table.item(row, column) for row in range(tab.table.rowCount())]
    return ''.join(item.text() for item in items if item is not None)


def _click(tab: CacheViewerTab, column: Column) -> None:
    header = tab.table.horizontalHeader()
    middle = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
    position = QPoint(middle, header.height() // 2)
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=position)
    QApplication.processEvents()


def _assert_default(tab: CacheViewerTab) -> None:
    assert _texts(tab, Column.ASSET_ID) == '1234'
    assert _texts(tab, Column.COUNTER) == '1234'
    assert tab.table.horizontalHeader().sortIndicatorSection() == NO_SORT_COLUMN


@pytest.mark.parametrize(
    'column,ascending',
    [(Column.SIZE, '3142'), (Column.CACHED_AT, '4321'), (Column.ASSET_ID, '1234')],
)
def test_a_third_click_returns_to_the_newest_cached_first(
    tab: CacheViewerTab, column: Column, ascending: str
) -> None:
    _assert_default(tab)

    _click(tab, column)
    assert _texts(tab, Column.ASSET_ID) == ascending
    assert tab.table.horizontalHeader().sortIndicatorSection() == column
    _click(tab, column)
    assert _texts(tab, Column.ASSET_ID) == ascending[::-1]
    assert _texts(tab, Column.COUNTER) == '1234'
    _fill(tab)
    assert _texts(tab, Column.ASSET_ID) == ascending[::-1]

    _click(tab, column)
    _assert_default(tab)
    _fill(tab)
    _assert_default(tab)


def test_hiding_the_sorted_column_returns_to_the_default(tab: CacheViewerTab) -> None:
    _click(tab, Column.SIZE)
    visibility = {column.key: column is not Column.SIZE for column in Column}

    tab._on_col_visibility_changed(visibility)  # pyright: ignore[reportPrivateUsage]
    QApplication.processEvents()

    _assert_default(tab)


def test_the_column_menu_keeps_the_current_order(
    tab: CacheViewerTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    def exec_menu(_menu: object, _position: QPoint) -> None:
        return

    menu = tab._get_or_create_col_menu()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(type(menu), 'exec', exec_menu)

    _click(tab, Column.COUNTER)
    _assert_default(tab)

    _click(tab, Column.SIZE)
    _click(tab, Column.COUNTER)
    assert _texts(tab, Column.ASSET_ID) == '3142'
    assert tab.table.horizontalHeader().sortIndicatorSection() == Column.SIZE
