"""Check that a texture pack's maps settle on a size, however tall the page is."""

from __future__ import annotations

import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from fleasion.cache.preview.texture_pack import FetchedTexture, PackContents, PackMap
from fleasion.utils.qt.jobs import Jobs
from fleasion.widgets.preview import texture_pack
from fleasion.widgets.preview.image_preview import ImagePreviewLabel


@pytest.fixture
def app() -> QApplication:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def test_map_width_never_depends_on_the_page_height(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    maps = tuple(PackMap(f'Map {slot}', str(slot), slot, f'1:{slot}') for slot in range(3))

    def read_pack(_data: bytes, _asset_id: str) -> PackContents:
        return PackContents(maps, '')

    # Nothing is fetched, so the other maps stay placeholders
    def run(*_args: object) -> None:
        return

    monkeypatch.setattr(texture_pack, 'read_pack', read_pack)
    jobs = Jobs()
    monkeypatch.setattr(jobs, 'run', run)

    def no_source(_map_id: str) -> FetchedTexture:
        raise AssertionError

    page = texture_pack.TexturePackPage(jobs)
    page.resize(300, 100)
    assert page.show_pack(b'', '1', no_source)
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
    page.close()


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
