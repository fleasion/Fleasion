"""Focus rings that show only while the keyboard is driving the interface.

A ring around the control that took focus from a click only repeats what the
pointer already shows, and it lingers once the pointer moves on. Rings are for
finding your place while moving focus from the keyboard, as `:focus-visible`
does in browsers.

Qt carries that distinction as each window's ``WA_KeyboardFocusChange`` flag,
which styles read through ``State_KeyboardFocusChange``. Qt raises it for Tab
alone, though, and clears it only when a click moves focus elsewhere. Arrow
keys move the current item or button too, and a click on the control that
already has focus keeps the flag raised. ``FocusRings`` closes both gaps.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QStyle, QWidget
from shiboken6 import isValid

if TYPE_CHECKING:
    from PySide6.QtGui import QKeyEvent


# Keys that move focus or the current item, so the ring shows where it went
_NAVIGATION_KEYS: Final = frozenset(
    {
        Qt.Key.Key_Tab,
        Qt.Key.Key_Backtab,
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_Up,
        Qt.Key.Key_Down,
        Qt.Key.Key_Home,
        Qt.Key.Key_End,
        Qt.Key.Key_PageUp,
        Qt.Key.Key_PageDown,
    }
)

# Pointer input hands control back to the mouse
_POINTER_EVENTS: Final = frozenset(
    {
        QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonDblClick,
        QEvent.Type.TouchBegin,
    }
)

_KEYBOARD_FOCUS: Final = Qt.WidgetAttribute.WA_KeyboardFocusChange


def focus_visible(widget: QWidget) -> bool:
    """Whether a widget that paints itself should draw its focus ring."""
    return widget.hasFocus() and widget.window().testAttribute(_KEYBOARD_FOCUS)


def keyboard_focus(state: QStyle.StateFlag) -> bool:
    """Whether a style option's state asks for a focus ring."""
    return bool(
        state & QStyle.StateFlag.State_HasFocus
        and state & QStyle.StateFlag.State_KeyboardFocusChange
    )


class FocusRings(QObject):
    """Raise a window's keyboard-focus flag on navigation keys and drop it on clicks."""

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Every event in the application passes through here; most leave at the type check
        kind = event.type()
        if kind == QEvent.Type.KeyPress:
            key_event: QKeyEvent = event  # pyright: ignore[reportAssignmentType] - Qt sends a QKeyEvent for KeyPress
            if key_event.key() in _NAVIGATION_KEYS and isinstance(watched, QWidget):
                _set_keyboard_focus(watched.window(), on=True)
        elif kind in _POINTER_EVENTS and isinstance(watched, QWidget):
            _set_keyboard_focus(watched.window(), on=False)
        return False

    def install(self, app: QApplication) -> None:
        app.installEventFilter(self)

    def remove(self, app: QApplication) -> None:
        app.removeEventFilter(self)

        # Qt alone raises the flag after Tab again, so no window keeps a stray ring
        for window in app.topLevelWidgets():
            if isValid(window):
                window.setAttribute(_KEYBOARD_FOCUS, on=False)


def _set_keyboard_focus(window: QWidget, *, on: bool) -> None:
    if not isValid(window) or window.testAttribute(_KEYBOARD_FOCUS) == on:
        return
    window.setAttribute(_KEYBOARD_FOCUS, on=on)

    # The focused control repaints with or without its ring; an item view
    # draws its current item inside the viewport
    focused = window.focusWidget()
    if focused is None or not isValid(focused):  # pyright: ignore[reportUnnecessaryComparison] - None when nothing has focus
        return
    focused.update()
    if isinstance(focused, QAbstractScrollArea):
        focused.viewport().update()
