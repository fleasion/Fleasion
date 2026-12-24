"""Exports from the scraper tab run in the background, and their formats are found cheaply."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QWidget

from fleasion.cache import cache_manager as cache_module
from fleasion.cache.export import Exports
from fleasion.cache.export_formats import ExportFormat
from fleasion.cache.records import AssetRecord
from fleasion.gui.cache_viewer import export_prompts
from fleasion.gui.cache_viewer.export_progress import ExportProgress
from fleasion.gui.cache_viewer.export_prompts import Exporter
from fleasion.gui.cache_viewer.export_queue import export_queue
from libfleasion import mesh

OGG = b'OggS\x00\x02' + bytes(32)
PNG = b'\x89PNG\r\n\x1a\n' + bytes(24)


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        QApplication.processEvents()
        time.sleep(0.001)


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> cache_module.CacheManager:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    return cache_module.CacheManager()


class Prompts(Exporter):
    """An exporter that records what it tells the user."""

    def __init__(self, parent: QWidget, exports: Exports) -> None:
        super().__init__(parent, exports)
        self.window = parent
        self.completed: list[list[Path]] = []

    def show_complete(self, title: str, message: str, paths: object) -> None:
        assert title and message
        self.completed.append(cast('list[Path]', paths))


@pytest.fixture
def prompts(cache: cache_module.CacheManager) -> Iterator[Prompts]:
    _app = QApplication.instance() or QApplication([])
    parent = QWidget()
    exporter = Prompts(parent, Exports(cache, lambda _asset_id: None))
    yield exporter
    exporter.stop_conversions()
    export_queue().shut_down()
    parent.deleteLater()
    QApplication.processEvents()


def _store(cache: cache_module.CacheManager, count: int) -> list[AssetRecord]:
    for number in range(count):
        cache.store_asset(str(number), 3, OGG)
    return cast('list[AssetRecord]', cache.list_assets(None))


def test_exporting_leaves_the_window_responsive(
    cache: cache_module.CacheManager, prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _store(cache, 3)
    export = cache.export_asset
    release = threading.Event()
    threads: list[threading.Thread] = []

    def slow_export(*args: object, **kwargs: object) -> Path | None:
        threads.append(threading.current_thread())
        assert release.wait(5)
        return cast('Callable[..., Path | None]', export)(*args, **kwargs)

    monkeypatch.setattr(cache, 'export_asset', slow_export)
    prompts.export_as(assets, ExportFormat.AUDIO)
    [progress] = prompts.window.findChildren(ExportProgress)
    _wait_until(progress.isVisible)
    assert progress.labelText() == '0 / 3'
    assert not prompts.completed

    release.set()
    _wait_until(lambda: bool(prompts.completed))
    assert len(prompts.completed[0]) == 3
    assert all(path.read_bytes() == OGG for path in prompts.completed[0])
    assert threading.current_thread() not in threads
    _wait_until(lambda: not prompts.window.findChildren(ExportProgress))


def test_stopping_an_export_leaves_out_the_rest(
    cache: cache_module.CacheManager, prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _store(cache, 5)
    started = threading.Event()
    release = threading.Event()

    def slow_export(*_args: object, **_kwargs: object) -> Path:
        started.set()
        assert release.wait(5)
        return Path('exported')

    monkeypatch.setattr(cache, 'export_asset', slow_export)
    prompts.export_as(assets, ExportFormat.AUDIO)
    assert started.wait(5)
    [progress] = prompts.window.findChildren(ExportProgress)
    [cancel] = progress.findChildren(QPushButton)
    cancel.click()
    assert progress.is_stopped()
    release.set()
    _wait_until(lambda: bool(prompts.completed))
    assert prompts.completed == [[Path('exported')]]


def test_copying_converts_in_the_background(
    cache: cache_module.CacheManager,
    prompts: Prompts,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    [asset] = _store(cache, 1)
    monkeypatch.setattr('tempfile.tempdir', str(tmp_path))
    told: list[str] = []

    def tell(_parent: object, _title: str, text: str) -> None:
        told.append(text)

    monkeypatch.setattr(QMessageBox, 'information', tell)
    monkeypatch.setattr(QMessageBox, 'warning', tell)
    copied: list[Path] = []
    monkeypatch.setattr(export_prompts, 'copy_file', copied.append)

    prompts.copy_converted(asset)
    _wait_until(lambda: bool(told))
    assert copied == [tmp_path / 'fleasion_clipboard' / '0.ogg']
    assert copied[0].read_bytes() == OGG

    # An asset the cache lost since says so
    cache.clear_memory_cache()
    cache.get_asset_path('0', 3).unlink()
    prompts.copy_converted(asset)
    _wait_until(lambda: len(told) == 2)
    assert len(copied) == 1


def test_formats_are_the_ones_every_asset_has(cache: cache_module.CacheManager) -> None:
    sounds = _store(cache, 3)
    exports = Exports(cache, lambda _asset_id: None)
    fallback = {ExportFormat.BIN, ExportFormat.RAW}
    assert exports.formats(sounds, edited=False) == fallback | {ExportFormat.AUDIO}

    cache.store_asset('image', 1, PNG)
    everything = cast('list[AssetRecord]', cache.list_assets(None))
    assert exports.formats(everything, edited=False) == fallback

    # They are found again once an asset is replaced
    cache.store_asset('0', 3, PNG)
    replaced = [asset for asset in cache.list_assets(None) if asset['id'] == '0']
    assert ExportFormat.PNG in exports.formats(
        cast('list[AssetRecord]', replaced), edited=False
    )


def test_formats_of_a_missing_file_are_not_remembered(cache: cache_module.CacheManager) -> None:
    [sound] = _store(cache, 1)
    path = cache.get_asset_path('0', 3)
    exports = Exports(cache, lambda _asset_id: None)
    for content in (None, b'', b'Og'):
        path.unlink(missing_ok=True)
        if content is not None:
            path.write_bytes(content)
        exports.formats([sound], edited=False)
    cache.store_asset('0', 3, OGG)
    assert ExportFormat.AUDIO in exports.formats([sound], edited=False)


def _held_export(
    cache: cache_module.CacheManager, monkeypatch: pytest.MonkeyPatch
) -> tuple[threading.Event, threading.Event]:
    """Have exports signal that they started, and wait to be released."""
    started = threading.Event()
    release = threading.Event()

    def export(*_args: object, **_kwargs: object) -> Path:
        started.set()
        assert release.wait(5)
        return Path('exported')

    monkeypatch.setattr(cache, 'export_asset', export)
    return started, release


def test_an_export_outlives_its_tab(
    cache: cache_module.CacheManager, prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _store(cache, 3)
    started, release = _held_export(cache, monkeypatch)
    prompts.export_as(assets, ExportFormat.AUDIO)
    assert started.wait(5)
    [progress] = prompts.window.findChildren(ExportProgress)
    _wait_until(progress.isVisible)
    prompts.detach()
    assert progress.isVisible()
    assert progress.parent() is None
    prompts.window.close()

    release.set()
    _wait_until(lambda: bool(prompts.completed))
    assert len(prompts.completed[0]) == 3
    assert not progress.isVisible()


def test_stopping_everything_waits_for_the_asset_being_written(
    cache: cache_module.CacheManager, prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _store(cache, 3)
    started, release = _held_export(cache, monkeypatch)
    prompts.export_as(assets, ExportFormat.AUDIO)
    prompts.export_as(assets, ExportFormat.AUDIO)
    assert started.wait(5)
    threading.Timer(0.1, release.set).start()
    export_queue().shut_down()
    assert release.is_set()

    # Neither says anything, and the next export runs as usual
    QApplication.processEvents()
    assert not prompts.completed
    prompts.export_as(assets, ExportFormat.AUDIO)
    _wait_until(lambda: bool(prompts.completed))


def test_the_last_asset_copied_ends_up_on_the_clipboard(
    cache: cache_module.CacheManager, prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _store(cache, 2)
    copy = prompts.exports.copy_file

    def slow_first(asset: AssetRecord, directory: Path) -> Path | None:
        if asset is assets[0]:
            time.sleep(0.1)
        return copy(asset, directory)

    copied: list[Path] = []
    monkeypatch.setattr(prompts.exports, 'copy_file', slow_first)
    monkeypatch.setattr(export_prompts, 'copy_file', copied.append)
    monkeypatch.setattr(QMessageBox, 'information', lambda *_args: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    for asset in assets:
        prompts.copy_converted(asset)
    _wait_until(lambda: len(copied) == 2)
    assert [path.stem for path in copied] == [asset['id'] for asset in assets]


def test_formats_found_in_part_of_a_file_are_forgotten_once_it_is_whole(
    cache: cache_module.CacheManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = b'version 1.00\n0\n[0,0,0][0,1,0][0,0,0][1,0,0][0,1,0][1,0,0][0,1,0][0,1,0][0,1,0]'
    whole = [False, True]
    monkeypatch.setattr(mesh, 'is_rigged', lambda _path: whole.pop(0))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    for rigged in (False, True):
        cache.store_asset('1', 4, data)
        formats = cache.get_available_export_formats_for_asset('1', 4)
        assert (ExportFormat.RIGGED_GLB in formats) is rigged


def test_copying_does_not_wait_for_an_export(
    cache: cache_module.CacheManager, prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _store(cache, 2)
    started, release = _held_export(cache, monkeypatch)
    prompts.export_as(assets, ExportFormat.AUDIO)
    assert started.wait(5)
    copied: list[Path] = []
    monkeypatch.setattr(export_prompts, 'copy_file', copied.append)
    monkeypatch.setattr(QMessageBox, 'information', lambda *_args: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    prompts.copy_converted(assets[0])
    _wait_until(lambda: bool(copied))
    assert not prompts.completed
    release.set()
