"""The scraper table changes only the rows that differ from the cache."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem

from fleasion.cache import cache_manager as cache_module
from fleasion.cache.names import NameResolver
from fleasion.cache.types import AssetEntry
from fleasion.gui.cache_viewer.columns import Column
from fleasion.gui.cache_viewer.rows import RecordItem, RowNumberDelegate, record_at
from fleasion.gui.cache_viewer.tab import CacheViewerTab
from fleasion.utils.roblox.asset_types import AssetType


def _skip_resolver(_resolver: NameResolver) -> None:
    pass


def _entry(number: int, asset_type: int = AssetType.Audio) -> AssetEntry:
    """An asset cached `number` minutes in, so higher numbers are newer."""
    return {
        'id': str(number),
        'type': asset_type,
        'type_name': 'Audio',
        'url': '',
        'size': 1000 - number,
        'compressed': False,
        'hash': f'hash{number:04d}',
        'cached_at': f'2026-01-01T{number // 60:02d}:{number % 60:02d}:00',
        'metadata': {},
    }


class Scraper:
    """A scraper tab over a cache that tests change by hand."""

    def __init__(self, count: int) -> None:
        self.cache = cache_module.CacheManager()
        for number in range(count):
            self.store(_entry(number))
        self.tab = CacheViewerTab(self.cache)
        self.table = self.tab.table
        self.tab.resize(900, 400)

    def store(self, entry: AssetEntry) -> None:
        self.cache.index['assets'][f'{entry["type"]}_{entry["id"]}'] = entry

    def forget(self, number: int) -> None:
        del self.cache.index['assets'][f'{int(AssetType.Audio)}_{number}']

    def check(self) -> None:
        """What the tab's timer does every few seconds."""
        cast('Callable[[], None]', getattr(self.tab, '_check_for_updates'))()
        QApplication.processEvents()

    def ids(self) -> list[str]:
        records = [record_at(self.table, row) for row in range(self.table.rowCount())]
        return [record['id'] for record in records if record is not None]

    def items(self) -> dict[str, RecordItem]:
        items = [self.table.item(row, Column.HASH_NAME) for row in range(self.table.rowCount())]
        return {item.record['id']: item for item in items if isinstance(item, RecordItem)}

    def row(self, asset_id: str) -> int:
        return self.ids().index(asset_id)

    def wait(self, condition: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < deadline
            QApplication.processEvents()
            time.sleep(0.001)


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[int], Scraper]]:
    _app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(cache_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(NameResolver, '_run', _skip_resolver)

    # Selecting a row would preview an asset that has no file
    monkeypatch.setattr(CacheViewerTab, '_preview_selected_asset', lambda *_args: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    made: list[Scraper] = []

    def build(count: int) -> Scraper:
        scraper = Scraper(count)
        made.append(scraper)
        scraper.tab.show()
        scraper.wait(lambda: scraper.tab.initial_population_ready)
        QApplication.processEvents()
        return scraper

    yield build
    for scraper in made:
        scraper.tab.shutdown()
        scraper.tab.close()
        scraper.tab.deleteLater()
    QApplication.processEvents()


def test_new_assets_add_rows_and_leave_the_others(make: Callable[[int], Scraper]) -> None:
    scraper = make(300)
    before = scraper.items()

    # Two rows picked by hand stay picked
    scraper.table.selectRow(scraper.row('250'))
    scraper.table.selectionModel().select(
        scraper.table.model().index(scraper.row('100'), 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    scraper.store(_entry(300))
    scraper.store(_entry(301))
    scraper.check()

    after = scraper.items()
    assert scraper.ids() == [str(number) for number in range(301, -1, -1)]
    assert all(after[asset_id] is item for asset_id, item in before.items())
    selected = {index.row() for index in scraper.table.selectionModel().selectedRows()}
    assert selected == {scraper.row('250'), scraper.row('100')}
    assert scraper.table.currentRow() == scraper.row('250')
    assert scraper.table.isSortingEnabled()
    assert scraper.table.updatesEnabled()
    assert not scraper.table.signalsBlocked()


def test_rows_wait_while_the_tab_is_hidden(make: Callable[[int], Scraper]) -> None:
    scraper = make(20)
    scraper.tab.hide()
    scraper.store(_entry(20))
    scraper.check()

    # The resolver still hears of the asset
    assert '20' not in scraper.ids()
    assert '20' in getattr(scraper.tab, '_asset_info')
    assert '21' in scraper.tab.stats_total_label.text()

    scraper.tab.show()
    assert scraper.ids()[0] == '20'


def test_removed_and_replaced_assets_change_their_rows(make: Callable[[int], Scraper]) -> None:
    scraper = make(20)
    scraper.table.selectRow(scraper.row('5'))
    kept = scraper.items()['7']
    scraper.forget(5)
    scraper.forget(6)
    replaced = _entry(8)
    replaced['size'] = 5000
    replaced['hash'] = 'again'
    scraper.store(replaced)
    scraper.check()

    assert '5' not in scraper.ids()
    assert '6' not in scraper.ids()
    assert scraper.items()['7'] is kept
    row = scraper.row('8')
    assert record_at(scraper.table, row) is replaced
    size, name = (scraper.table.item(row, column) for column in (Column.SIZE, Column.HASH_NAME))
    assert size is not None and size.text() == '4.9 KB'
    assert name is not None and name.text() == 'again'

    # Losing the selected row picks no neighbour, and it is picked again if it returns
    assert scraper.table.currentRow() == -1
    scraper.store(_entry(5))
    scraper.check()
    assert scraper.table.currentRow() == scraper.row('5')


def test_a_change_of_most_rows_keeps_the_selection(
    make: Callable[[int], Scraper],
) -> None:
    scraper = make(50)
    scraper.table.selectRow(scraper.row('10'))
    for number in range(50, 400):
        scraper.store(_entry(number))
    for number in range(20, 50):
        scraper.forget(number)
    scraper.check()

    assert scraper.ids() == [str(number) for number in (*range(399, 49, -1), *range(19, -1, -1))]
    assert scraper.table.currentRow() == scraper.row('10')


def test_an_unfinished_first_population_is_filled_again(make: Callable[[int], Scraper]) -> None:
    scraper = make(100)
    listed = getattr(scraper.tab, '_listed_assets')()
    steps = getattr(scraper.tab, '_populate_table_steps')(listed)
    next(steps)
    steps.close()
    assert len(scraper.ids()) < 100

    getattr(scraper.tab, '_refresh_assets')()
    assert scraper.ids() == [str(number) for number in range(99, -1, -1)]


def test_new_rows_do_not_move_the_view(make: Callable[[int], Scraper]) -> None:
    scraper = make(300)
    top = scraper.table.rowAt(0)
    assert top == 0
    scraper.store(_entry(300))
    scraper.check()
    assert scraper.ids()[scraper.table.rowAt(0)] == '300'

    scraper.table.verticalScrollBar().setValue(120)
    looking_at = scraper.ids()[scraper.table.rowAt(0)]
    for number in range(301, 320):
        scraper.store(_entry(number))
    scraper.check()
    assert scraper.ids()[scraper.table.rowAt(0)] == looking_at


def test_new_rows_follow_the_sort_and_are_numbered(make: Callable[[int], Scraper]) -> None:
    scraper = make(30)
    scraper.table.sortByColumn(Column.SIZE, Qt.SortOrder.AscendingOrder)
    QApplication.processEvents()
    entry = _entry(30)
    entry['size'] = 985
    scraper.store(entry)
    scraper.check()

    sizes = [record.get('size', 0) for row in range(31) if (record := record_at(scraper.table, row))]
    assert sizes == sorted(sizes)
    infos = getattr(scraper.tab, '_asset_info')
    assert all(infos[asset_id]['row'] == row for row, asset_id in enumerate(scraper.ids()))

    delegate = scraper.table.itemDelegateForColumn(Column.COUNTER)
    assert isinstance(delegate, RowNumberDelegate)
    option = QStyleOptionViewItem()
    delegate.initStyleOption(option, scraper.table.model().index(30, Column.COUNTER))
    assert getattr(option, 'text') == '31'


def test_a_texture_pack_shows_the_slots_captured_since(make: Callable[[int], Scraper]) -> None:
    scraper = make(5)
    scraper.store(_entry(5, AssetType.TexturePack))
    scraper.check()
    size = scraper.table.item(scraper.row('5'), Column.SIZE)
    assert size is not None and size.text() == '995.0 B'

    slot = scraper.cache.get_texturepack_slot_path('5', 0)
    slot.parent.mkdir(parents=True, exist_ok=True)
    slot.write_bytes(b'0' * 2048)
    scraper.store(_entry(6))
    scraper.check()
    size = scraper.table.item(scraper.row('5'), Column.SIZE)
    assert size is not None and size.text() == '2.0 KB'


def test_resolved_names_show_on_their_rows_in_a_table_sorted_by_name(
    make: Callable[[int], Scraper],
) -> None:
    scraper = make(30)
    scraper.table.sortByColumn(Column.HASH_NAME, Qt.SortOrder.AscendingOrder)
    QApplication.processEvents()
    infos = getattr(scraper.tab, '_asset_info')
    names = {str(number): f'name{(number * 7) % 30:02d}' for number in range(30)}
    for asset_id, name in names.items():
        infos[asset_id]['resolved_name'] = name
    getattr(scraper.tab, '_names').resolved.emit(list(names))

    shown = [item.text() for item in scraper.items().values()]
    assert shown == sorted(names.values())
    assert all(item.text() == names[asset_id] for asset_id, item in scraper.items().items())

    # Hashes come back, each on its own row
    scraper.tab.set_show_names(False)
    assert all(
        item.text() == f'hash{int(asset_id):04d}' for asset_id, item in scraper.items().items()
    )


def test_searching_lists_matches_without_the_blacklisted(make: Callable[[int], Scraper]) -> None:
    scraper = make(40)
    kept = scraper.items()['12']
    getattr(scraper.tab, '_apply_blacklist')(['11'])
    scraper.tab.search_box.setText('hash001')
    scraper.wait(lambda: len(scraper.ids()) < 40)
    assert scraper.ids() == [str(number) for number in (19, 18, 17, 16, 15, 14, 13, 12, 10)]
    assert scraper.items()['12'] is kept

    scraper.tab.search_box.clear()
    scraper.wait(lambda: len(scraper.ids()) == 39)
    assert '11' not in scraper.ids()
