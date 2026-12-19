"""Flat Glass repaints replace stale pixels and keep surfaces neutral."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, override

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QScrollArea, QVBoxLayout, QWidget

from fleasion.appearance import ACCENTS
from fleasion.gui.glass import surface
from fleasion.gui.glass.state import GlassSettings, state
from fleasion.gui.theme import ThemeManager

if TYPE_CHECKING:
    from collections.abc import Iterator
    from PySide6.QtGui import QPaintEvent


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> Iterator[QApplication]:
    existing = QApplication.instance()
    application = existing if isinstance(existing, QApplication) else QApplication([])
    monkeypatch.setattr(state, 'settings', GlassSettings())
    monkeypatch.setattr(state, 'base_palette', None)
    monkeypatch.setattr(state, 'dark', True)
    yield application


def _image() -> QImage:
    result = QImage(180, 120, QImage.Format.Format_ARGB32_Premultiplied)
    result.fill(Qt.GlobalColor.transparent)
    return result


def _paint(image: QImage, clip: QRect | None = None) -> None:
    painter = QPainter(image)
    if clip is not None:
        painter.setClipRect(clip)
    surface.paint_glass(painter, QRectF(0.5, 0.5, 179, 119), 14)
    painter.end()


def test_repaint_erases_previous_ui_pixels(app: QApplication) -> None:
    fresh = _image()
    _paint(fresh)
    previous = _image()
    painter = QPainter(previous)
    painter.fillRect(20, 20, 120, 60, QColor('#ff1a37'))
    painter.setPen(Qt.GlobalColor.white)
    painter.drawText(25, 45, 'Previous layout')
    painter.end()
    _paint(previous)
    assert previous == fresh
    for _ in range(4):
        _paint(previous)
    assert previous == fresh


def test_partial_repaint_replaces_only_the_dirty_region(app: QApplication) -> None:
    fresh = _image()
    _paint(fresh)
    dirty = QRect(25, 20, 40, 50)
    previous = _image()
    previous.fill(QColor('#ff1a37'))
    _paint(previous, dirty)
    assert previous.pixelColor(dirty.center()) == fresh.pixelColor(dirty.center())
    assert previous.pixelColor(5, 5) == QColor('#ff1a37')


@pytest.mark.parametrize('dark', [False, True])
def test_accent_does_not_change_background_pixels(app: QApplication, dark: bool) -> None:
    state.dark = dark
    reference = _image()
    state.settings.accent = 'Ice'
    _paint(reference)
    for accent in ACCENTS:
        state.settings.accent = accent
        image = _image()
        _paint(image)
        assert image == reference, accent


def test_flat_surface_has_opaque_center_and_clear_corners(app: QApplication) -> None:
    image = _image()
    _paint(image)
    assert image.pixelColor(90, 60).alpha() == 255
    assert image.pixelColor(0, 0).alpha() == 0


def test_live_backing_store_has_no_old_content_after_move_and_scroll(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous_style = ThemeManager._style  # pyright: ignore[reportPrivateUsage]
    previous_mode = ThemeManager._color_mode  # pyright: ignore[reportPrivateUsage]
    previous_accent = ThemeManager._accent  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(state, '_settings', None)
    window = QDialog()
    window.resize(400, 260)
    layout = QVBoxLayout(window)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    content.setMinimumHeight(700)
    label = QLabel('Previous layout', content)
    label.setStyleSheet('background-color: red; color: white;')
    label.setGeometry(20, 70, 140, 30)
    scroll.setWidget(content)
    layout.addWidget(scroll)
    try:
        ThemeManager.apply_appearance('Glass', 'Dark', 'Ice')
        window.show()
        app.processEvents()
        previous_position = label.mapTo(window, QPoint(50, 15))
        label.move(180, 180)
        app.processEvents()
        for offset in (0, 30, 85, 0):
            scroll.verticalScrollBar().setValue(offset)
            app.processEvents()
            store = window.backingStore()
            assert store is not None
            device = store.paintDevice()
            assert isinstance(device, QImage)
            cached = device.copy()
            fresh = window.grab().toImage()
            assert cached.pixelColor(previous_position) == fresh.pixelColor(previous_position)
            for x in range(30, 350, 40):
                for y in range(40, 220, 30):
                    assert cached.pixelColor(x, y) == fresh.pixelColor(x, y), (offset, x, y)
    finally:
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        ThemeManager.apply_appearance(previous_style, previous_mode, previous_accent)


def test_table_edits_and_scrolling_repaint_only_exposed_pixels(app: QApplication) -> None:
    from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

    class Table(QTableWidget):
        @override
        def paintEvent(self, event: QPaintEvent, /) -> None:
            paints.append(event.rect())
            super().paintEvent(event)

    paints: list[QRect] = []
    previous = ThemeManager._style, ThemeManager._color_mode, ThemeManager._accent  # pyright: ignore[reportPrivateUsage]
    ThemeManager.apply_appearance('Glass', 'Dark', 'Ice')
    table = Table(100, 4)
    item = QTableWidgetItem('Original')
    table.setItem(2, 1, item)
    table.resize(600, 380)
    try:
        table.show()
        app.processEvents()
        app.processEvents()
        viewport = table.viewport()
        paints.clear()
        item.setText('Changed')
        app.processEvents()
        assert paints and all(rect.width() < viewport.width() // 2 for rect in paints)
        assert any(rect.contains(table.visualItemRect(item).center()) for rect in paints)
        paints.clear()
        table.verticalScrollBar().setValue(1)
        app.processEvents()
        assert paints and all(rect.height() < viewport.height() // 2 for rect in paints)
    finally:
        table.close()
        table.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        ThemeManager.apply_appearance(*previous)
