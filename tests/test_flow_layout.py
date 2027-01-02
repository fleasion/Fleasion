"""Wrapping rows of widgets: when they wrap, and which side they start from."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QWidget

from fleasion.widgets.flow_layout import FlowLayout

if TYPE_CHECKING:
    from PySide6.QtCore import QSize


class _Box(QWidget):
    def __init__(self, width: int, minimum: int) -> None:
        super().__init__()
        self.setFixedHeight(10)
        self.setMinimumWidth(minimum)
        self._hint = super().sizeHint().expandedTo(self.minimumSize())
        self._hint.setWidth(width)
        self._hint.setHeight(10)

    @override
    def sizeHint(self) -> QSize:
        return self._hint


def _arranged(
    width: int, direction: Qt.LayoutDirection = Qt.LayoutDirection.LeftToRight
) -> list[QRect]:
    """Where a 100 and a 50 pixel wide item, which may shrink to 40, go in this width."""
    owner = QWidget()
    owner.setLayoutDirection(direction)
    layout = FlowLayout(owner, spacing=5)
    boxes = [_Box(100, 40), _Box(50, 40)]
    for box in boxes:
        layout.add(box)
    layout.setGeometry(QRect(0, 0, width, 100))
    return [QRect(box.geometry()) for box in boxes]


@pytest.mark.usefixtures('qapp')
def test_items_share_a_row_until_they_no_longer_fit() -> None:
    assert _arranged(155) == [QRect(0, 0, 100, 10), QRect(105, 0, 50, 10)]
    assert _arranged(154) == [QRect(0, 0, 100, 10), QRect(0, 15, 50, 10)]


@pytest.mark.usefixtures('qapp')
def test_an_item_wider_than_the_layout_shrinks_to_fit() -> None:
    assert _arranged(80) == [QRect(0, 0, 80, 10), QRect(0, 15, 50, 10)]


@pytest.mark.usefixtures('qapp')
def test_right_to_left_rows_start_from_the_right() -> None:
    assert _arranged(200, Qt.LayoutDirection.RightToLeft) == [
        QRect(100, 0, 100, 10),
        QRect(45, 0, 50, 10),
    ]
