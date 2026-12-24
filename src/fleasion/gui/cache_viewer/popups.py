"""Placing the filter menus beside the buttons that open them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint

from fleasion.widgets.scrolling_menu import ScrollingMenu

if TYPE_CHECKING:
    from PySide6.QtWidgets import QMenu, QPushButton


def open_beside(menu: QMenu, button: QPushButton) -> None:
    """Open a menu below a button, or above it without room, and on the button's own screen.

    Qt may move a menu that reaches past the screen to another monitor, so
    its position always leaves room for all of it.
    """
    screen = button.screen().availableGeometry()
    top = button.mapToGlobal(button.rect().topLeft())
    bottom = button.mapToGlobal(button.rect().bottomLeft())

    # A long menu scrolls instead of filling the screen
    if isinstance(menu, ScrollingMenu):
        menu.constrain_to_available_geometry(screen, bottom.y())
    else:
        menu.adjustSize()
    size = menu.sizeHint()

    x = max(screen.left(), min(bottom.x(), screen.right() - size.width()))
    if bottom.y() + size.height() <= screen.bottom():
        y = bottom.y()
    elif top.y() - size.height() >= screen.top():
        y = top.y() - size.height()
    else:
        y = max(screen.top(), screen.bottom() - size.height())
    menu.exec(QPoint(x, y))
