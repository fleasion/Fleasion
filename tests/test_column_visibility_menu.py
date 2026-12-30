import os

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent

from fleasion.gui.cache_viewer.columns import SCRAPER_COLUMNS, ColumnVisibilityMenu

pytestmark = pytest.mark.usefixtures('qapp')


def _release(menu: ColumnVisibilityMenu, button: Qt.MouseButton, pos: QPoint) -> None:
    event = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        QPointF(pos),
        QPointF(menu.mapToGlobal(pos)),
        button,
        button,
        Qt.KeyboardModifier.NoModifier,
    )
    menu.mouseReleaseEvent(event)


def test_column_visibility_menu_ignores_right_button_release() -> None:
    visibility = {key: default for key, _label, default, _width in SCRAPER_COLUMNS}
    menu = ColumnVisibilityMenu(visibility)
    menu.adjustSize()

    action = menu.actions()[0]
    pos = menu.actionGeometry(action).center()
    _release(menu, Qt.MouseButton.RightButton, pos)

    assert action.isChecked()


def test_column_visibility_menu_toggles_on_left_button_release() -> None:
    visibility = {key: default for key, _label, default, _width in SCRAPER_COLUMNS}
    menu = ColumnVisibilityMenu(visibility)
    menu.adjustSize()

    action = menu.actions()[0]
    pos = menu.actionGeometry(action).center()
    _release(menu, Qt.MouseButton.LeftButton, pos)

    assert not action.isChecked()
