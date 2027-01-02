"""The scraper table changes only the rows that differ from the cache."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QItemSelectionModel, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QStyleOptionViewItem, QWidget

from fleasion.cache import cache_manager as cache_module
from fleasion.cache.asset_content import AssetContent
from fleasion.cache.asset_types import asset_type_display_name
from fleasion.cache.export import Exports
from fleasion.cache.export_formats import ExportFormat
from fleasion.cache.names import NameResolver
from fleasion.cache.records import (
    ALL_SEARCH_COL_KEYS,
    AssetRecord,
    ResolvedAssetInfo,
    matches_search,
)
from fleasion.cache.types import AssetEntry
from fleasion.config.settings import Layout
from fleasion.gui.cache_viewer import tab as tab_module
from fleasion.gui.cache_viewer.columns import Column
from fleasion.gui.cache_viewer.export_prompts import Exporter
from fleasion.gui.cache_viewer.rows import RecordItem, RowNumberDelegate
from fleasion.gui.cache_viewer.tab import CacheViewerTab
from fleasion.gui.cache_viewer.table import AssetTable
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.utils.roblox.web import AssetMetadata
from fleasion.widgets.table_items import NumericSortItem
from libfleasion import texture
from tests.waiting import process_events_until

pytestmark = pytest.mark.usefixtures('qapp')


def _skip_resolver(_resolver: NameResolver) -> None:
    pass


def _entry(number: int, asset_type: int = AssetType.Audio) -> AssetEntry:
    """An asset cached after those with lower numbers, five of them in every second."""
    second, part = divmod(number, 5)
    return {
        'id': str(number),
        'type': asset_type,
        'type_name': 'Audio',
        'url': '',
        'size': 1000 - number,
        'compressed': False,
        'hash': f'hash{number:04d}',
        'cached_at': f'2026-01-01T00:{second // 60:02d}:{second % 60:02d}.{part}00000',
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
        self.cache.revision += 1

    def forget(self, number: int) -> None:
        del self.cache.index['assets'][f'{int(AssetType.Audio)}_{number}']
        self.cache.revision += 1

    def check(self) -> None:
        """What the tab's timer does every few seconds."""
        cast('Callable[[], None]', getattr(self.tab, '_check_for_updates'))()
        QApplication.processEvents()

    def ids(self) -> list[str]:
        records = [self.table.record_at(row) for row in range(self.table.rowCount())]
        return [record['id'] for record in records if record is not None]

    def items(self) -> dict[str, RecordItem]:
        items = [self.table.item(row, Column.HASH_NAME) for row in range(self.table.rowCount())]
        return {item.record['id']: item for item in items if isinstance(item, RecordItem)}

    def row(self, asset_id: str) -> int:
        return self.ids().index(asset_id)


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[int], Scraper]]:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    monkeypatch.setattr(NameResolver, '_run', _skip_resolver)

    # Selecting a row would preview an asset that has no file
    monkeypatch.setattr(CacheViewerTab, '_preview_selected_asset', lambda *_args: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    made: list[Scraper] = []

    def build(count: int) -> Scraper:
        scraper = Scraper(count)
        made.append(scraper)

        # Like the dashboard's, the tab first lists the cache while hidden
        process_events_until(lambda: scraper.tab.initial_population_ready)
        scraper.tab.show()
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

    # The resolver still hears of the asset, from a listing in the background
    process_events_until(lambda: '20' in getattr(scraper.tab, '_asset_info'))
    assert '20' not in scraper.ids()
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
    replaced['cached_at'] = '2026-02-01T00:00:00'
    scraper.store(replaced)
    scraper.check()

    assert '5' not in scraper.ids()
    assert '6' not in scraper.ids()
    assert scraper.items()['7'] is kept
    row = scraper.row('8')
    assert row == 0
    assert scraper.table.record_at(row) is replaced
    size, name = (scraper.table.item(row, column) for column in (Column.SIZE, Column.HASH_NAME))
    assert size is not None and size.text() == '4.9 KB'
    assert name is not None and name.text() == 'again'

    # Losing the selected row picks no neighbour, and it is picked again if it returns
    assert scraper.table.currentRow() == -1
    scraper.store(_entry(5))
    scraper.check()
    assert scraper.table.currentRow() == scraper.row('5')


def test_an_asset_stored_again_moves_up_without_a_new_one(
    make: Callable[[int], Scraper],
) -> None:
    scraper = make(0)
    data = b'OggS' + bytes(20)
    for number in range(4):
        scraper.cache.store_asset(str(number), 3, data)
    scraper.check()
    assert scraper.ids() == ['3', '2', '1', '0']

    # As when a game is rejoined after a restart, here with new content too
    scraper.cache.store_asset('1', 3, data + bytes(1000))
    scraper.check()
    assert scraper.ids() == ['1', '3', '2', '0']
    assert _texts(scraper, Column.SIZE)['1'] == '1.0 KB'

    # Saving resolved names changes no asset, so nothing is listed again
    revision = scraper.cache.revision
    scraper.cache.save_index()
    assert scraper.cache.revision == revision
    scraper.cache.delete_assets_batch([('3', 3)])
    scraper.cache.delete_asset('2', 3)
    scraper.check()
    assert scraper.ids() == ['1', '0']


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
    steps = scraper.table.fill(listed)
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
    row_of = getattr(scraper.table, '_row_of')
    scraper.table.sortByColumn(Column.SIZE, Qt.SortOrder.DescendingOrder)
    assert scraper.ids()[0] == '0'
    assert row_of(('0', AssetType.Audio)) == 0
    scraper.table.sortByColumn(Column.SIZE, Qt.SortOrder.AscendingOrder)
    entry = _entry(30)
    entry['size'] = 985
    scraper.store(entry)
    scraper.check()

    sizes = [record.get('size', 0) for row in range(31) if (record := scraper.table.record_at(row))]
    assert sizes == sorted(sizes)
    assert all(
        row_of((asset_id, AssetType.Audio)) == row for row, asset_id in enumerate(scraper.ids())
    )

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
    assert '11' not in scraper.ids()
    scraper.tab.search_box.setText('hash001')
    process_events_until(lambda: len(scraper.ids()) < 39)
    assert scraper.ids() == [str(number) for number in (19, 18, 17, 16, 15, 14, 13, 12, 10)]
    assert scraper.items()['12'] is kept

    scraper.tab.search_box.clear()
    process_events_until(lambda: len(scraper.ids()) == 39)
    assert scraper.ids() == [str(number) for number in range(39, -1, -1) if number != 11]

    # One taken off the blacklist comes back, in its place
    getattr(scraper.tab, '_apply_blacklist')([])
    assert scraper.ids() == [str(number) for number in range(39, -1, -1)]


def _texts(scraper: Scraper, column: Column) -> dict[str, str]:
    """What a column shows, by asset ID."""
    model = scraper.table.model()
    delegate = scraper.table.itemDelegateForColumn(column) or scraper.table.itemDelegate()
    texts: dict[str, str] = {}
    for row, asset_id in enumerate(scraper.ids()):
        option = QStyleOptionViewItem()
        getattr(delegate, 'initStyleOption')(option, model.index(row, column))
        texts[asset_id] = getattr(option, 'text')
    return texts


def test_a_click_on_the_counter_header_keeps_the_sort(make: Callable[[int], Scraper]) -> None:
    scraper = make(30)
    header = scraper.table.horizontalHeader()
    header.setSortIndicator(Column.COUNTER, Qt.SortOrder.AscendingOrder)
    assert scraper.ids() == [str(number) for number in range(29, -1, -1)]
    assert header.sortIndicatorSection() == Column.CACHED_AT


@pytest.mark.parametrize('cached_at_shown', [True, False])
def test_a_third_click_on_a_header_goes_back_to_the_newest_first(
    make: Callable[[int], Scraper], cached_at_shown: bool
) -> None:
    scraper = make(30)
    newest = [str(number) for number in range(29, -1, -1)]
    header = scraper.table.horizontalHeader()
    header.setSectionHidden(Column.CACHED_AT, not cached_at_shown)

    def click(column: Column) -> None:
        middle = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
        position = QPoint(middle, header.height() // 2)
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QApplication.processEvents()

    # The hash follows the number, so names sort the other way round
    for _ in range(2):
        click(Column.HASH_NAME)
        assert scraper.ids() == newest[::-1]
        click(Column.HASH_NAME)
        assert header.sortIndicatorSection() == Column.HASH_NAME
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        click(Column.HASH_NAME)
        assert header.sortIndicatorSection() == Column.CACHED_AT
        assert scraper.ids() == newest

    # It holds for assets stored from then on, and every row is still found
    scraper.store(_entry(30))
    scraper.check()
    assert scraper.ids() == ['30', *newest]
    row_of = getattr(scraper.table, '_row_of')
    assert row_of(('0', AssetType.Audio)) == 30

    # Cached At itself goes between the newest and the oldest first
    if cached_at_shown:
        click(Column.CACHED_AT)
        assert scraper.ids() == ['30', *newest][::-1]
        click(Column.CACHED_AT)
        assert scraper.ids() == ['30', *newest]


def test_records_that_change_in_place_are_drawn_again(make: Callable[[int], Scraper]) -> None:
    """As when Load Assets stamps and names assets the table listed while they downloaded."""
    scraper = make(30)
    scraper.cache.update_asset_timestamps({'3_5': '2026-03-01T00:00:00'})
    scraper.tab._on_assets_loaded(  # pyright: ignore[reportPrivateUsage]
        {
            '5': AssetMetadata(
                name='Five',
                type=3,
                creator_id=7,
                creator_type=1,
                creator_name='Someone',
                created_at='2020-01-01T00:00:00',
                updated_at='2021-01-01T00:00:00',
            )
        }
    )
    assert scraper.ids()[0] == '5'
    assert _texts(scraper, Column.HASH_NAME)['5'] == 'Five'
    assert _texts(scraper, Column.CREATOR)['5'] == 'Someone'
    assert _texts(scraper, Column.CACHED_AT)['5'] == '2026-03-01 00:00:00'

    # Exporting a game dump corrects types in the cache as it names assets
    scraper.table.selectRow(scraper.row('9'))
    exporter = getattr(scraper.tab, '_exporter')

    def game_dump(_assets: object) -> dict[str, dict[str, int]]:
        scraper.cache.set_content('9', 3, AssetContent.MESH)
        return {}

    exporter.exports.game_dump = game_dump
    exporter.export_game_dump(scraper.table.selected())
    assert _texts(scraper, Column.TYPE)['9'] == 'Mesh'

    # An asset stored again is drawn from its new record
    again = _entry(9)
    again['content'] = AssetContent.IMAGE.value
    scraper.store(again)
    scraper.table.redraw([cast('AssetRecord', again)])
    assert _texts(scraper, Column.TYPE)['9'] == 'Image'
    assert scraper.table.record_at(scraper.row('9')) is again


def test_corrected_types_reach_their_rows_in_a_table_sorted_by_type(
    make: Callable[[int], Scraper], monkeypatch: pytest.MonkeyPatch
) -> None:
    scraper = make(0)
    scraper.table.sortByColumn(Column.TYPE, Qt.SortOrder.AscendingOrder)
    contents = (AssetContent.MESH, AssetContent.AUDIO, None)
    probed: list[str] = []

    def probe(asset_id: str, _asset_type: int) -> AssetContent | None:
        probed.append(asset_id)
        return contents[int(asset_id) % 3]

    monkeypatch.setattr(scraper.cache, 'probe_content', probe)
    for number in range(40):
        scraper.store(_entry(number, AssetType.Image))
    scraper.check()
    process_events_until(lambda: 'Audio' in _texts(scraper, Column.TYPE).values())
    names = ('Mesh', 'Audio', 'Image')
    assert _texts(scraper, Column.TYPE) == {str(n): names[n % 3] for n in range(40)}
    assert list(_texts(scraper, Column.TYPE).values()) == sorted(
        _texts(scraper, Column.TYPE).values()
    )

    # None is read twice
    scraper.store(_entry(40, AssetType.Audio))
    scraper.check()
    QTest.qWait(150)
    assert len(probed) == 40


def test_images_stored_as_meshes_are_listed_as_images(
    make: Callable[[int], Scraper], monkeypatch: pytest.MonkeyPatch
) -> None:
    scraper = make(0)

    def probe(_asset_id: str, _asset_type: int) -> AssetContent:
        return AssetContent.IMAGE

    monkeypatch.setattr(scraper.cache, 'probe_content', probe)
    scraper.store(_entry(1, AssetType.Mesh))
    scraper.check()

    process_events_until(lambda: _texts(scraper, Column.TYPE) == {'1': 'Image'})


def test_names_resolved_during_the_first_listing_are_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    cache = cache_module.CacheManager()
    names = NameResolver(cache, enabled=lambda: True)
    table = AssetTable(cache, names)
    assets = [cast('AssetRecord', _entry(number)) for number in range(99, -1, -1)]
    steps = table.fill(assets)
    try:
        next(steps)
        names.asset_info['99']['resolved_name'] = 'Early'
        table.show_resolved(['99'])

        # Nor does another edit turn sorting on under it
        table.set_show_creator_ids(enabled=True)
        assert not table.isSortingEnabled()
        for _ in steps:
            pass
        shown = [table.item(row, Column.HASH_NAME) for row in range(100)]
        assert [item.text() for item in shown if item is not None][:2] == ['Early', 'hash0098']
        sizes = [table.item(row, Column.SIZE) for row in range(100)]
        assert [item.text() for item in sizes if item is not None] == [
            f'{901 + row}.0 B' for row in range(100)
        ]
        assert names.listed == {str(number) for number in range(100)}
    finally:
        table.deleteLater()


def test_a_tab_shown_at_once_still_fills_in_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    monkeypatch.setattr(NameResolver, '_run', _skip_resolver)
    cache = cache_module.CacheManager()
    for number in range(2000):
        cache.index['assets'][f'3_{number}'] = _entry(number)
    tab = CacheViewerTab(cache)
    population = getattr(tab, '_table_population')
    check = cast('Callable[[], None]', getattr(tab, '_check_for_updates'))
    try:
        tab.show()
        process_events_until(lambda: population.running)
        assert tab.table.record_at(1999) is None

        # An asset stored meanwhile is noticed at the next check
        cache.index['assets']['3_2000'] = _entry(2000)
        cache.revision += 1
        check()
        assert population.running
        process_events_until(lambda: tab.initial_population_ready, seconds=10)
        assert tab.table.rowCount() == 2000
        check()
        assert tab.table.rowCount() == 2001
    finally:
        tab.shutdown()
        tab.close()
        tab.deleteLater()


def test_a_failed_first_listing_is_tried_again(
    make: Callable[[int], Scraper], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = AssetTable.fill
    failures = [1]

    def fill(table: AssetTable, assets: list[AssetRecord]) -> Iterator[None]:
        if failures:
            failures.clear()
            raise OSError('disk')
        yield from original(table, assets)

    monkeypatch.setattr(AssetTable, 'fill', fill)
    monkeypatch.setattr('fleasion.gui.cache_viewer.tab._UPDATE_CHECK_MS', 20)
    assert len(make(40).ids()) == 40


def test_results_of_an_older_search_are_dropped(
    make: Callable[[int], Scraper], monkeypatch: pytest.MonkeyPatch
) -> None:
    scraper = make(40)
    release = threading.Event()

    def slow_match(*_args: object) -> bool:
        assert release.wait(5)
        return False

    monkeypatch.setattr(tab_module, 'matches_search', slow_match)
    scraper.tab.search_box.setText('slow')
    searches = getattr(scraper.tab, '_searches')
    process_events_until(lambda: bool(getattr(searches, '_running')))
    scraper.tab.search_box.clear()
    getattr(scraper.tab, '_refresh_assets')()
    release.set()
    process_events_until(lambda: not getattr(searches, '_running'))
    assert len(scraper.ids()) == 40


def test_assets_of_two_types_can_share_an_id(make: Callable[[int], Scraper]) -> None:
    scraper = make(3)
    scraper.store(_entry(1, AssetType.Animation))
    scraper.check()
    assert scraper.ids() == ['2', '1', '1', '0']
    getattr(scraper.tab, '_asset_info')['1']['resolved_name'] = 'Both'
    getattr(scraper.tab, '_names').resolved.emit(['1'])
    names = [item.text() for row in range(4) if (item := scraper.table.item(row, 1)) is not None]
    assert names == ['hash0002', 'Both', 'Both', 'hash0000']


def test_deleting_the_selected_assets(
    make: Callable[[int], Scraper], monkeypatch: pytest.MonkeyPatch
) -> None:
    def agree(*_args: object) -> QMessageBox.StandardButton:
        return QMessageBox.StandardButton.Yes

    told: list[object] = []
    monkeypatch.setattr(QMessageBox, 'question', agree)
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: told.append(args))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    scraper = make(0)
    for number in range(5):
        scraper.cache.store_asset(str(number), 3, b'OggS' + bytes(20))
    scraper.check()
    scraper.table.selectRow(scraper.row('3'))
    getattr(scraper.tab, '_delete_selected')()
    process_events_until(lambda: bool(told))
    assert '3' not in scraper.ids()
    assert len(scraper.ids()) == 4



def test_deleting_the_cache_waits_for_exports_without_blocking(
    make: Callable[[int], Scraper], monkeypatch: pytest.MonkeyPatch
) -> None:
    def agree(*_args: object) -> QMessageBox.StandardButton:
        return QMessageBox.StandardButton.Yes

    told: list[str] = []

    def tell(_parent: object, _title: str, text: str) -> None:
        told.append(text)

    monkeypatch.setattr(QMessageBox, 'question', agree)
    monkeypatch.setattr(QMessageBox, 'information', tell)
    monkeypatch.setattr(QMessageBox, 'critical', tell)
    scraper = make(0)
    for number in range(5):
        scraper.cache.store_asset(str(number), 3, b'OggS' + bytes(20))
    scraper.check()

    # An export from a dashboard closed since, in the middle of an asset
    release = threading.Event()
    exported: list[str] = []

    def export(asset_id: str, *_args: object, **_kwargs: object) -> None:
        exported.append(asset_id)
        assert release.wait(5)
        scraper.cache.get_asset_path(asset_id, 3)

    monkeypatch.setattr(scraper.cache, 'export_asset', export)
    window = QWidget()
    earlier = Exporter(window, Exports(scraper.cache, lambda _asset_id: None))
    monkeypatch.setattr(earlier, 'show_complete', lambda *_args: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    assets = [asset for _name, asset in _all(scraper)]
    earlier.export_as(assets, ExportFormat.AUDIO)
    process_events_until(lambda: bool(exported))
    earlier.detach()

    button = getattr(scraper.tab, '_delete_db_btn')
    button.click()
    assert not button.isEnabled()
    assert len(scraper.ids()) == 5
    release.set()
    process_events_until(lambda: bool(told))
    assert len(exported) == 1
    assert button.isEnabled()
    assert scraper.ids() == []
    assert [path.name for path in scraper.cache.cache_dir.iterdir()] == ['index.json']
    window.deleteLater()


def _all(scraper: Scraper) -> list[tuple[str, AssetRecord]]:
    scraper.table.selectAll()
    return scraper.table.selected()


def test_columns_are_kept_in_the_layout(tmp_path: Path) -> None:
    layout = Layout(scraper_column_visibility={'url': True, 'cached_at': False})
    cache = cast('cache_module.CacheManager', None)
    names = NameResolver(cache, enabled=lambda: True)
    table = AssetTable(cache, names, layout=layout)
    try:
        assert table.isColumnHidden(Column.CACHED_AT)
        assert not table.isColumnHidden(Column.URL)
        assert table.horizontalHeader().sortIndicatorSection() == Column.CACHED_AT
        table.sortByColumn(Column.SIZE, Qt.SortOrder.AscendingOrder)

        # Hiding the column the rows are sorted by goes back to the newest first
        changed: list[bool] = []
        table.columns_changed.connect(lambda: changed.append(True))
        visibility = {**layout.scraper_column_visibility, 'size': False}
        shown = {column.key: visibility.get(column.key, True) for column in Column if column}
        getattr(table, '_on_visibility_changed')(shown)
        assert table.horizontalHeader().sortIndicatorSection() == Column.CACHED_AT
        assert layout.scraper_column_visibility['size'] is False
        table.setColumnWidth(Column.HASH_NAME, 321)
        assert layout.scraper_column_widths['hash_name'] == 321
        QApplication.processEvents()
        assert changed
        assert table.wanted_width() > 321
    finally:
        table.deleteLater()


def test_every_asset_type_has_a_name() -> None:
    unnamed = [kind.name for kind in AssetType if asset_type_display_name(kind).isdecimal()]
    assert unnamed == []


def test_search_looks_only_in_the_chosen_columns() -> None:
    asset: AssetRecord = {
        'id': '123',
        'type': 3,
        'type_name': 'Audio',
        'hash': 'abc',
        'url': 'https://x.test',
        'cached_at': '2026-01-02T03:04:05.678',
    }
    info: ResolvedAssetInfo = {'resolved_name': 'Song', 'creator_name': 'Ann', 'created_at': None}
    for text, column in (
        ('23', 'id'),
        ('aud', 'type'),
        ('song', 'name'),
        ('ann', 'creator'),
        ('x.test', 'url'),
        ('bc', 'hash'),
        ('2026-01-02 03', 'cached_at'),
        ('02t03', 'cached_at'),
    ):
        assert matches_search(asset, text, info, {column})
        assert not matches_search(asset, text, info, ALL_SEARCH_COL_KEYS - {column})
    assert not matches_search(asset, 'none', info, ALL_SEARCH_COL_KEYS)


def test_upgrading_the_selected_image_refreshes_the_open_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    monkeypatch.setattr(NameResolver, '_run', _skip_resolver)
    scraper = Scraper(0)
    try:
        process_events_until(lambda: scraper.tab.initial_population_ready)
        scraper.tab.show()
        QApplication.processEvents()

        low_png = texture.RgbaImage(16, 16, bytes((255, 0, 0, 255)) * (16 * 16)).to_png()
        high_png = texture.RgbaImage(64, 64, bytes((0, 255, 0, 255)) * (64 * 64)).to_png()

        assert scraper.cache.store_asset('777', AssetType.Image, low_png)
        scraper.check()
        scraper.table.selectRow(0)
        scraper.table.setCurrentCell(0, Column.HASH_NAME)
        QApplication.processEvents()

        def source_width() -> int:
            pixmap = scraper.tab.preview.image_label.__dict__.get('_source_pixmap')
            return pixmap.width() if pixmap is not None and not pixmap.isNull() else 0

        process_events_until(
            lambda: (
                scraper.tab.preview.asset is not None
                and scraper.tab.preview.asset.data == low_png
                and source_width() == 16
            )
        )

        # When a higher-resolution mip-pack replaces the cached asset, both the row and preview update
        assert scraper.cache.store_asset('777', AssetType.Image, high_png)
        scraper.check()

        process_events_until(
            lambda: (
                scraper.tab.preview.asset is not None
                and scraper.tab.preview.asset.data == high_png
                and source_width() == 64
            )
        )
        size_item = scraper.table.item(0, Column.SIZE)
        assert isinstance(size_item, NumericSortItem)
        assert size_item.numeric_val == len(high_png)
    finally:
        scraper.tab.shutdown()
        scraper.tab.close()
        scraper.tab.deleteLater()
        QApplication.processEvents()
