"""What previews and the scraper's dialogs leave behind, and what they wait for."""

from __future__ import annotations

import os
import struct
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QFontDatabase, QFontMetrics
from PySide6.QtWidgets import QApplication, QMessageBox

from fleasion.cache.asset_content import AssetContent
from fleasion.cache.cache_manager import CacheManager
from fleasion.cache.names import NameResolver
from fleasion.cache.preview.content import PreviewAsset
from fleasion.gui.cache_viewer import dialogs, export_prompts, tab as tab_module
from fleasion.gui.cache_viewer.dialogs import BlacklistDialog, LoadAssetsDialog
from fleasion.gui.cache_viewer.export_prompts import Exporter
from fleasion.gui.cache_viewer.tab import CacheViewerTab
from fleasion.utils.qt import jobs
from fleasion.widgets.preview.font_viewer import FontViewerWidget
from fleasion.widgets.preview.panel import PreviewPanel

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fleasion.cache.export import Exports


@pytest.fixture(autouse=True)
def app() -> QApplication:
    return cast('QApplication', QApplication.instance() or QApplication([]))


@pytest.fixture(autouse=True)
def errors(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    shown: list[str] = []

    def record(_parent: object, _title: str, text: str) -> None:
        shown.append(text)

    monkeypatch.setattr(QMessageBox, 'critical', record)
    return shown


def _delete_later() -> None:
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _wait_until(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not done() and time.monotonic() < deadline:
        QApplication.processEvents()
    assert done()


#
# Fonts
#


def _font(family: str, advance: int) -> bytes:
    """A TrueType font whose only letter, A, is a box of the given width."""
    points = ((0, 0), (0, 700), (advance, 700), (advance, 0))
    glyph = struct.pack('>hhhhhHH', 1, 0, 0, advance, 700, 3, 0) + b'\x01' * 4
    for axis in range(2):
        previous = 0
        for point in points:
            glyph += struct.pack('>h', point[axis] - previous)
            previous = point[axis]
    glyph += bytes(-len(glyph) % 4)

    names = b''
    records = b''
    for name_id, text in ((1, family), (2, 'Regular'), (4, family), (6, family)):
        encoded = text.encode('utf-16-be')
        records += struct.pack('>6H', 3, 1, 0x409, name_id, len(encoded), len(names))
        names += encoded

    segments = struct.pack('>7H', 4, 32, 0, 4, 4, 1, 0) + struct.pack(
        '>9H', 65, 0xFFFF, 0, 65, 0xFFFF, (1 - 65) & 0xFFFF, 1, 0, 0
    )
    tables = {
        b'OS/2': struct.pack('>HhHHH', 0, advance, 400, 5, 0)
        + bytes(22)
        + bytes(10)
        + struct.pack('>4I', 1, 0, 0, 0)
        + b'test'
        + struct.pack('>HHHhhhHH', 0x40, 65, 65, 800, -200, 0, 800, 200),
        b'cmap': struct.pack('>HHHHI', 0, 1, 3, 1, 12) + segments,
        b'glyf': glyph,
        b'head': struct.pack(
            '>IIIIHHQQhhhhHHhhh',
            *(0x10000, 0x10000, 0, 0x5F0F3CF5, 0, 1000, 0, 0),
            *(0, 0, advance, 700, 0, 8, 2, 1, 0),
        ),
        b'hhea': struct.pack('>IhhhHhhhhhh4hhH', 0x10000, 800, -200, 0, advance, *([0] * 11), 2),
        b'hmtx': struct.pack('>HhHh', advance, 0, advance, 0),
        b'loca': struct.pack('>3I', 0, 0, len(glyph)),
        b'maxp': struct.pack('>I14H', 0x10000, 2, 4, 1, 0, 0, 1, *([0] * 8)),
        b'name': struct.pack('>HHH', 0, 4, 6 + len(records)) + records + names,
        b'post': struct.pack('>IIhhIIIII', 0x30000, 0, 0, 0, 0, 0, 0, 0, 0),
    }

    offset = 12 + 16 * len(tables)
    directory = struct.pack('>IHHHH', 0x10000, len(tables), 128, 3, 32)
    body = b''
    for tag, table in tables.items():
        padded = table + bytes(-len(table) % 4)
        checksum = sum(struct.unpack(f'>{len(padded) // 4}I', padded)) & 0xFFFFFFFF
        directory += tag + struct.pack('>III', checksum, offset + len(body), len(table))
        body += padded
    return directory + body


def _letter_width(viewer: FontViewerWidget) -> int:
    return QFontMetrics(viewer.preview_text.font()).horizontalAdvance('A' * 10)


def _viewer(panel: PreviewPanel) -> FontViewerWidget:
    (viewer,) = panel.findChildren(FontViewerWidget)
    return viewer


def test_font_previews_leave_no_font_behind() -> None:
    panel = PreviewPanel(placeholder='')
    panel.show_asset(PreviewAsset(_font('Fleasion Left', 500), AssetContent.FONT))
    assert 'Fleasion Left' in QFontDatabase.families()

    panel.show_text('something else')
    assert 'Fleasion Left' not in QFontDatabase.families()

    panel.show_asset(PreviewAsset(_font('Fleasion Left', 500), AssetContent.FONT))
    panel.shutdown()
    panel.deleteLater()
    assert 'Fleasion Left' not in QFontDatabase.families()


def test_a_font_viewer_of_its_own_unloads_its_font_when_deleted() -> None:
    viewer = FontViewerWidget(_font('Fleasion Alone', 500))
    assert 'Fleasion Alone' in QFontDatabase.families()

    viewer.deleteLater()
    _delete_later()

    assert 'Fleasion Alone' not in QFontDatabase.families()


def test_a_second_font_of_the_same_name_shows_its_own_letters() -> None:
    panel = PreviewPanel(placeholder='')
    panel.show_asset(PreviewAsset(_font('Fleasion Twin', 300), AssetContent.FONT))
    narrow = _letter_width(_viewer(panel))

    panel.show_asset(PreviewAsset(_font('Fleasion Twin', 900), AssetContent.FONT))
    _delete_later()
    wide = _letter_width(_viewer(panel))

    assert wide == pytest.approx(narrow * 3, rel=0.1)
    panel.shutdown()
    panel.deleteLater()


#
# Slow networks
#


@pytest.fixture
def slow_network() -> Iterator[threading.Event]:
    """Set by the test's end, so no background thread outlives it."""
    answered = threading.Event()
    threading.Timer(5, answered.set).start()
    yield answered
    answered.set()
    _wait_until(lambda: not jobs._unfinished)  # pyright: ignore[reportPrivateUsage]


def test_closing_a_preview_does_not_wait_for_its_download(slow_network: threading.Event) -> None:
    started = threading.Event()
    panel = PreviewPanel(placeholder='')

    def fetch() -> PreviewAsset:
        started.set()
        slow_network.wait()
        return PreviewAsset(b'', None)

    panel.load(fetch)
    assert started.wait(5)

    before = time.monotonic()
    panel.shutdown()
    panel.deleteLater()
    _delete_later()

    assert time.monotonic() - before < 1


def test_closing_the_load_dialog_does_not_wait_for_its_downloads(
    monkeypatch: pytest.MonkeyPatch, slow_network: threading.Event
) -> None:
    started = threading.Event()

    class _Loader(dialogs.AssetLoaderThread):
        def run(self) -> None:
            started.set()
            slow_network.wait()

    monkeypatch.setattr(dialogs, 'AssetLoaderThread', _Loader)
    dialog = LoadAssetsDialog(cast('CacheManager', None), None)
    dialog._text.setPlainText('1')  # pyright: ignore[reportPrivateUsage]
    dialog._load()  # pyright: ignore[reportPrivateUsage]
    assert started.wait(5)

    before = time.monotonic()
    dialog.close()
    _delete_later()

    assert time.monotonic() - before < 1


#
# Blacklist and exports
#


def test_the_blacklist_dialog_opens_with_an_id_that_is_not_a_number() -> None:
    dialog = BlacklistDialog({'20', 'abc', '3', '²'})
    text = dialog._text.toPlainText()  # pyright: ignore[reportPrivateUsage]

    assert set(text.split(', ')) == {'20', 'abc', '3', '²'}
    assert text.index('3') < text.index('20')
    dialog.deleteLater()


class _FakeExports:
    directory = Path()

    @staticmethod
    def game_dump(_assets: object) -> dict[str, dict[str, str]]:
        return {'Image': {'name': '1'}}

    @staticmethod
    def slot_files(_asset_id: str) -> list[tuple[Path, str]]:
        return [(Path(__file__), 'copy.ktx2')]


def test_a_game_dump_or_slot_export_that_cannot_be_written_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, errors: list[str]
) -> None:
    missing = tmp_path / 'missing'

    def choose_file(*_args: object) -> tuple[str, str]:
        return str(missing / 'dump.json'), ''

    def choose_folder(*_args: object) -> str:
        return str(missing)

    monkeypatch.setattr(export_prompts.QFileDialog, 'getSaveFileName', choose_file)
    monkeypatch.setattr(export_prompts.QFileDialog, 'getExistingDirectory', choose_folder)
    exporter = Exporter(cast('CacheViewerTab', None), cast('Exports', _FakeExports()))

    exporter.export_game_dump([])
    assert len(errors) == 1
    exporter.export_slot_ktx2('5')
    assert len(errors) == 2
    assert all(str(missing) in error for error in errors)


#
# The scraper tab
#


@pytest.fixture
def scraper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CacheViewerTab]:
    monkeypatch.setattr('fleasion.cache.cache_manager.SCRAPER_CACHE_DIR', tmp_path / 'cache')
    monkeypatch.setattr('fleasion.cache.cache_manager.EXPORTS_DIR', tmp_path / 'exports')

    def stay_offline(_self: NameResolver) -> None: ...

    monkeypatch.setattr(NameResolver, 'start', stay_offline)
    tab = CacheViewerTab(CacheManager())
    _wait_until(lambda: tab.initial_population_ready)
    yield tab
    tab.close()
    tab.deleteLater()
    _delete_later()


def test_a_hidden_scraper_lists_the_cache_once_per_change_off_the_gui_thread(
    scraper: CacheViewerTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing_threads: list[threading.Thread] = []
    manager = scraper.cache_manager
    list_assets = manager.list_assets

    def listed(asset_types: set[int | str] | None = None) -> object:
        listing_threads.append(threading.current_thread())
        return list_assets(asset_types)

    monkeypatch.setattr(manager, 'list_assets', listed)
    manager.store_asset('77', 1, b'\x89PNG\r\n\x1a\n' + bytes(32))
    for _ in range(3):
        scraper._check_for_updates()  # pyright: ignore[reportPrivateUsage]
        _wait_until(lambda: '77' in scraper._asset_info)  # pyright: ignore[reportPrivateUsage]
    assert len(listing_threads) == 1
    assert listing_threads[0] is not threading.main_thread()

    # Showing the tab still lists what came in
    scraper.show()
    records = scraper.table.nearby_records()
    assert [record['id'] for record in records] == ['77']


def test_the_filter_popups_are_deleted_once_closed(
    scraper: CacheViewerTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    def do_nothing(*_args: object) -> None: ...

    monkeypatch.setattr(tab_module, 'open_beside', do_nothing)
    for _ in range(3):
        scraper._show_filter_popup()  # pyright: ignore[reportPrivateUsage]
        scraper._show_search_col_popup()  # pyright: ignore[reportPrivateUsage]
    _delete_later()

    assert not scraper.findChildren(tab_module.CategoryFilterPopup)
    assert not scraper.findChildren(tab_module.ColumnFilterPopup)
