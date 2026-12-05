"""Focus rings follow the keyboard and clicks leave none behind."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QPushButton, QVBoxLayout

from fleasion.widgets.focus_rings import FocusRings, focus_visible

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def rings() -> Iterator[QApplication]:
    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else QApplication([])
    tracker = FocusRings()
    tracker.install(app)
    try:
        yield app
    finally:
        tracker.remove(app)


def _dialog() -> tuple[QDialog, QListWidget, QPushButton, QPushButton]:
    dialog = QDialog()
    layout = QVBoxLayout(dialog)
    items = QListWidget()
    items.addItems(['one', 'two', 'three'])
    browse = QPushButton('Browse')
    ok = QPushButton('OK')
    ok.setDefault(True)
    for widget in (items, browse, ok):
        layout.addWidget(widget)
    dialog.show()
    QTest.qWaitForWindowExposed(dialog)
    return dialog, items, browse, ok


@pytest.mark.usefixtures('rings')
def test_arrow_keys_raise_the_ring_and_a_click_drops_it() -> None:
    dialog, items, _browse, _ok = _dialog()
    first = items.visualItemRect(items.item(0)).center()
    QTest.mouseClick(items.viewport(), Qt.MouseButton.LeftButton, pos=first)
    assert items.hasFocus()
    assert not focus_visible(items)

    QTest.keyClick(items, Qt.Key.Key_Down)
    assert focus_visible(items)

    # A click on the view that already has focus still drops the ring
    QTest.mouseClick(items.viewport(), Qt.MouseButton.LeftButton, pos=first)
    assert not focus_visible(items)
    dialog.close()
