"""Only keyboard focus moves a dialog's default; main-window dialogs have none."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QPushButton, QVBoxLayout

from fleasion.widgets.dialog_defaults import DialogDefaults, mark_main_window

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def defaults() -> Iterator[QApplication]:
    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else QApplication([])
    tracker = DialogDefaults()
    tracker.install(app)
    try:
        yield app
    finally:
        tracker.remove(app)


def _dialog(*, main_window: bool = False) -> tuple[QDialog, QLineEdit, QPushButton, QPushButton]:
    dialog = QDialog()
    if main_window:
        mark_main_window(dialog)
    layout = QVBoxLayout(dialog)
    field = QLineEdit()
    browse = QPushButton('Browse')
    ok = QPushButton('OK')
    if not main_window:
        ok.setDefault(True)
    for widget in (field, browse, ok):
        layout.addWidget(widget)
    dialog.show()
    QTest.qWaitForWindowExposed(dialog)
    field.setFocus(Qt.FocusReason.OtherFocusReason)
    return dialog, field, browse, ok


@pytest.mark.usefixtures('defaults')
def test_clicked_button_keeps_the_dialog_default() -> None:
    dialog, _field, browse, ok = _dialog()
    QTest.mouseClick(browse, Qt.MouseButton.LeftButton)
    assert browse.hasFocus()
    assert ok.isDefault()
    assert not browse.isDefault()

    # Focus leaving restores the button as auto-default for keyboard use
    ok.setFocus(Qt.FocusReason.OtherFocusReason)
    assert browse.autoDefault()
    dialog.close()


@pytest.mark.usefixtures('defaults')
def test_focus_returning_with_the_window_keeps_the_dialog_default() -> None:
    # A subwindow closing hands focus back to the button that opened it
    dialog, _field, browse, ok = _dialog()
    QTest.mouseClick(browse, Qt.MouseButton.LeftButton)
    browse.clearFocus()
    browse.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
    assert browse.hasFocus()
    assert not browse.isDefault()
    assert ok.isDefault()
    dialog.close()


@pytest.mark.usefixtures('defaults')
def test_tab_still_hands_the_default_to_the_focused_button() -> None:
    dialog, field, browse, ok = _dialog()
    QTest.keyClick(field, Qt.Key.Key_Tab)
    assert browse.hasFocus()
    assert browse.isDefault()
    assert not ok.isDefault()
    dialog.close()


@pytest.mark.usefixtures('defaults')
def test_main_window_dialogs_have_no_default_button() -> None:
    dialog, field, browse, ok = _dialog(main_window=True)
    assert not browse.isDefault()
    assert not ok.isDefault()

    # Buttons added later give it up too, and Tab hands it to none of them
    late = QPushButton('Late', dialog)
    late.show()
    QTest.keyClick(field, Qt.Key.Key_Tab)
    assert browse.hasFocus()
    assert not any(button.isDefault() for button in (browse, ok, late))
    dialog.close()
