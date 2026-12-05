"""Dialog default buttons that follow intent rather than whichever button had focus last.

Qt hands a dialog's default to any auto-default push button that takes focus,
for any reason. A click on Browse or Add, or the window becoming active again
after a subwindow closes, repaints that button as the default and leaves it so
until focus moves on. Only keyboard navigation moves the default here, where
the focused button is the one Enter is expected to press; otherwise the
dialog's own default keeps it.

Some windows are dialogs only for Qt's convenience and act as main windows,
like the dashboard. Marked with ``mark_main_window``, they have no default
button at all: Qt would otherwise promote the first button it finds, and Enter
in any text field would press it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QPushButton, QWidget

if TYPE_CHECKING:
    from PySide6.QtGui import QFocusEvent
    from PySide6.QtWidgets import QApplication, QDialog


# Focus moved here by the keyboard, so the button may take the default
_KEYBOARD_REASONS: Final = frozenset(
    {
        Qt.FocusReason.TabFocusReason,
        Qt.FocusReason.BacktabFocusReason,
        Qt.FocusReason.ShortcutFocusReason,
    }
)

# Marks a push button whose dialog default was held back while it has focus
_HELD_DEFAULT: Final = 'fleasionHeldDefault'

# Marks a dialog that acts as a main window
_MAIN_WINDOW: Final = 'fleasionMainWindow'


def mark_main_window(dialog: QDialog) -> None:
    """Give a dialog that acts as a main window no default button."""
    dialog.setProperty(_MAIN_WINDOW, True)  # ruff: ignore[boolean-positional-value-in-call] - Qt API


def _in_main_window(widget: QWidget) -> bool:
    return bool(widget.window().property(_MAIN_WINDOW))


class DialogDefaults(QObject):
    """Hold back the default from buttons focused by the pointer or window switches."""

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Every event in the application passes through here; most leave at the type check
        kind = event.type()
        if kind == QEvent.Type.FocusIn and isinstance(watched, QPushButton):
            focus_event: QFocusEvent = event  # pyright: ignore[reportAssignmentType] - Qt sends a QFocusEvent for FocusIn
            _hold_default(watched, focus_event.reason())
        elif kind == QEvent.Type.FocusOut and isinstance(watched, QPushButton):
            _release_default(watched)
        elif kind == QEvent.Type.Polish and isinstance(watched, QPushButton):
            # Buttons built after the window was shown, such as on preloaded tabs
            if _in_main_window(watched):
                watched.setAutoDefault(False)
        elif (
            kind == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and watched.isWindow()
            and watched.property(_MAIN_WINDOW)
        ):
            # Qt picks a default from the auto-default buttons right after showing a
            # dialog, so every button already in it gives that up first. Subwindows
            # it owns are windows of their own and keep their defaults
            for button in watched.findChildren(QPushButton):
                if _in_main_window(button):
                    button.setAutoDefault(False)
                    button.setDefault(False)
        return False

    def install(self, app: QApplication) -> None:
        app.installEventFilter(self)

    def remove(self, app: QApplication) -> None:
        app.removeEventFilter(self)


def _hold_default(button: QPushButton, reason: Qt.FocusReason) -> None:
    """Keep a button focused other than by the keyboard from taking the default.

    Runs before the button's own focus handler, which promotes only buttons
    that are auto-default at that moment
    """
    if reason in _KEYBOARD_REASONS or not button.autoDefault() or button.isDefault():
        return
    button.setProperty(_HELD_DEFAULT, True)  # ruff: ignore[boolean-positional-value-in-call] - Qt API
    button.setAutoDefault(False)


def _release_default(button: QPushButton) -> None:
    # Restored before the button's own focus-out handler, which then finds
    # nothing to hand back since the button never took the default
    if button.property(_HELD_DEFAULT):
        button.setProperty(_HELD_DEFAULT, None)
        button.setAutoDefault(True)
