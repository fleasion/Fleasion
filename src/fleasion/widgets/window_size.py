"""Window sizes that fit the screen."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

if TYPE_CHECKING:
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QWidget

_MAX_SCREEN_FRACTION = 0.9
"""How much of the available screen a window may take up when it opens."""


def largest_opening_size(window: QWidget) -> QSize:
    """The most space a new window should take up on the screen it will open on."""
    # Qt opens a new dialog on the screen with the cursor, not on window.screen()
    screen = QApplication.screenAt(QCursor.pos()) or window.screen()
    return screen.availableGeometry().size() * _MAX_SCREEN_FRACTION
