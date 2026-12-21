"""Check how a texture pack's maps load, are kept, and settle on a size."""

from __future__ import annotations

import io
import os
import threading
import time
from typing import TYPE_CHECKING

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from fleasion.cache.preview.texture_pack import (
    FetchedTexture,
    PackContents,
    PackMap,
    RecentDownloads,
)
from fleasion.utils.qt.jobs import Jobs
from fleasion.widgets.preview import texture_pack
from fleasion.widgets.preview.image_preview import ImagePreviewLabel

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture
def app() -> QApplication:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


@pytest.fixture
def three_maps(monkeypatch: pytest.MonkeyPatch) -> None:
    maps = tuple(PackMap(f'Map {slot}', str(slot), slot, f'1:{slot}') for slot in range(3))

    def read_pack(_data: bytes, _asset_id: str) -> PackContents:
        return PackContents(maps, '')

    monkeypatch.setattr(texture_pack, 'read_pack', read_pack)


def _process_until(app: QApplication, done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not done():
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(0.001)


@pytest.mark.usefixtures('three_maps')
def test_maps_load_and_a_failed_one_says_why(app: QApplication) -> None:
    buffer = io.BytesIO()
    Image.new('RGB', (600, 600), (10, 20, 30)).save(buffer, 'PNG')

    def source(map_id: str) -> FetchedTexture:
        if map_id == '1':
            msg = 'no such map'
            raise OSError(msg)
        return FetchedTexture(buffer.getvalue(), f'hash {map_id}')

    page = texture_pack.TexturePackPage()
    page.resize(300, 400)
    page.show()
    assert page.show_pack(b'', '1', source)
    labels = page.findChildren(ImagePreviewLabel)
    _process_until(app, lambda: not any('...' in label.text() for label in labels))

    color = labels[0].pixmap().toImage().pixelColor(5, 5)
    assert (color.red(), color.green(), color.blue()) == (10, 20, 30)
    assert 'no such map' in labels[1].text()
    assert not labels[2].pixmap().isNull()
    page.wait()
    page.close()


def test_waiting_jobs_respect_the_limit_and_never_start_once_outdated(app: QApplication) -> None:
    release = threading.Event()
    started: list[int] = []
    done: list[int] = []
    jobs = Jobs(limit=2)

    def work(number: int) -> int:
        started.append(number)
        release.wait(5)
        return number

    def ignore(_error: str) -> None:
        return

    for number in range(5):
        jobs.run(lambda number=number: work(number), done.append, ignore)
    _process_until(app, lambda: len(started) == 2)

    jobs.advance()
    jobs.run(lambda: work(9), done.append, ignore)
    release.set()
    _process_until(app, lambda: done == [9])
    assert sorted(started) == [0, 1, 9]
    jobs.wait()


def test_jobs_can_go_right_after_waiting_for_them(app: QApplication) -> None:
    results: list[int] = []

    def ignore(_error: str) -> None:
        return

    for _ in range(20):
        jobs = Jobs()
        jobs.run(lambda: 1, results.append, ignore)
        jobs.wait()
        del jobs
        app.processEvents()
    assert results == []


def test_recent_downloads_are_kept_up_to_their_size() -> None:
    downloads: list[str] = []
    recent = RecentDownloads(max_bytes=10)

    def get(map_id: str, size: int = 4) -> bytes:
        def download() -> bytes:
            downloads.append(map_id)
            return bytes(size)

        return recent.get(map_id, download)

    get('a')
    get('b')
    get('a')
    assert downloads == ['a', 'b']

    # Over the limit, the one unused for longest goes
    get('c')
    get('a')
    assert downloads == ['a', 'b', 'c']
    get('b')
    assert downloads == ['a', 'b', 'c', 'b']

    # One too large to keep is still returned
    assert len(get('huge', 11)) == 11


@pytest.mark.usefixtures('three_maps')
def test_map_width_never_depends_on_the_page_height(app: QApplication) -> None:
    def no_source(_map_id: str) -> FetchedTexture:
        raise OSError

    page = texture_pack.TexturePackPage()
    page.resize(300, 100)
    assert page.show_pack(b'', '1', no_source)
    page.cancel()
    page.show()

    pixmap = QPixmap(512, 512)
    pixmap.fill(Qt.GlobalColor.gray)
    label = page.findChildren(ImagePreviewLabel)[0]
    label.setStyleSheet('')
    label.set_image(pixmap)

    # Heights around the point where the content only just fits
    sizes: set[tuple[int, int]] = set()
    for height in range(100, 1200, 25):
        page.resize(300, height)
        for _ in range(5):
            app.processEvents()
        sizes.add((label.width(), label.height()))
    assert len(sizes) == 1
    page.wait()
    page.close()
