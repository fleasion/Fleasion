# pyright: reportPrivateUsage=false
"""Keys that Qt also uses for navigation can be captured as FastFlag keybinds."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from fleasion.gui.modifications_tab import LinuxHotkeyCaptureDialog, WindowsHotkeyCaptureDialog

if TYPE_CHECKING:
    from fleasion.gui.linux_hotkeys import LinuxHotkeyService

_NAVIGATION_KEYS = [
    (Qt.Key.Key_Space, 0x39, 0x20, ' '),
    (Qt.Key.Key_Return, 0x1C, 0x0D, '\r'),
    (Qt.Key.Key_Enter, 0x1C, 0x0D, '\r'),
    (Qt.Key.Key_Left, 0x4B, 0x25, ''),
    (Qt.Key.Key_Right, 0x4D, 0x27, ''),
    (Qt.Key.Key_Up, 0x48, 0x26, ''),
    (Qt.Key.Key_Down, 0x50, 0x28, ''),
    (Qt.Key.Key_Tab, 0x0F, 0x09, '\t'),
    (Qt.Key.Key_Escape, 0x01, 0x1B, '\x1b'),
]
_KEYS = pytest.mark.parametrize(
    ('key', 'scan_code', 'virtual_key', 'text'),
    _NAVIGATION_KEYS,
    ids=[key.name.removeprefix('Key_') for key, *_rest in _NAVIGATION_KEYS],
)


class _Service(QObject):
    key_pressed = Signal(int, int)
    key_released = Signal(int)
    wheel_scrolled = Signal(int, int)


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    return cast('QApplication', instance) if instance is not None else QApplication([])


def _show(app: QApplication, dialog: QDialog) -> None:
    dialog.show()
    dialog.activateWindow()
    assert QTest.qWaitForWindowActive(dialog)
    app.processEvents()


def _type(
    app: QApplication, dialog: QDialog, key: Qt.Key, scan_code: int, virtual_key: int, text: str
) -> None:
    """Send a key to whatever has the focus, as the platform does."""
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        receiver = app.focusWidget() or dialog
        event = QKeyEvent(
            kind, key, Qt.KeyboardModifier.NoModifier, scan_code, virtual_key, 0, text
        )
        QApplication.sendEvent(receiver, event)
        app.processEvents()


@_KEYS
def test_the_windows_dialog_captures_navigation_keys(
    app: QApplication, key: Qt.Key, scan_code: int, virtual_key: int, text: str
) -> None:
    dialog = WindowsHotkeyCaptureDialog('FFlagTest')
    _show(app, dialog)

    _type(app, dialog, key, scan_code, virtual_key, text)

    assert not dialog.clear_requested
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.binding is not None
    assert dialog.binding['scan_code'] == scan_code


@_KEYS
def test_navigation_keys_leave_the_linux_dialog_to_the_input_reader(
    app: QApplication, key: Qt.Key, scan_code: int, virtual_key: int, text: str
) -> None:
    service = _Service()
    dialog = LinuxHotkeyCaptureDialog('FFlagTest', cast('LinuxHotkeyService', service))
    _show(app, dialog)

    # Qt can deliver the key before the reader's thread does
    _type(app, dialog, key, scan_code, virtual_key, text)
    assert dialog.isVisible()

    service.key_pressed.emit(57, 0)
    assert not dialog.clear_requested
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.binding == {'platform': 'linux_evdev', 'scan_code': 57, 'modifiers': 0}


def test_the_buttons_still_work_with_the_mouse(app: QApplication) -> None:
    dialog = WindowsHotkeyCaptureDialog('FFlagTest')
    _show(app, dialog)
    clear = next(
        button for button in dialog.findChildren(QPushButton) if button.text() == 'Clear Keybind'
    )

    QTest.mouseClick(clear, Qt.MouseButton.LeftButton)

    assert dialog.clear_requested
    assert dialog.result() == QDialog.DialogCode.Accepted
