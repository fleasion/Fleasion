"""What the rows of the assets table are made of: the record each one shows, and its number."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStyledItemDelegate, QTableWidgetItem

from .columns import Column

if TYPE_CHECKING:
    from PySide6.QtCore import QModelIndex, QPersistentModelIndex
    from PySide6.QtWidgets import QStyleOptionViewItem, QTableWidget

    from fleasion.cache.records import AssetRecord


class RecordItem(QTableWidgetItem):
    """A row's name item, which carries the asset the row shows.

    The record is kept in Python, as item data would copy it on every read.
    """

    def __init__(self, text: str, record: AssetRecord) -> None:
        super().__init__(text)
        self.record = record


class RowNumberDelegate(QStyledItemDelegate):
    """Numbers rows from 1 in the order they show, whatever they are sorted by."""

    @override
    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)
        option.features |= option.ViewItemFeature.HasDisplay  # pyright: ignore[reportAttributeAccessIssue]
        option.displayAlignment = Qt.AlignmentFlag.AlignCenter  # pyright: ignore[reportAttributeAccessIssue]
        option.text = str(index.row() + 1)  # pyright: ignore[reportAttributeAccessIssue]


def number_item() -> QTableWidgetItem:
    """The item of a row's number, which can't be selected or take keyboard focus from the row."""
    item = QTableWidgetItem()
    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemNeverHasChildren)
    return item


def record_at(table: QTableWidget, row: int) -> AssetRecord | None:
    """The asset a row shows, or None for no row or one not filled yet."""
    item = table.item(row, Column.HASH_NAME)
    return item.record if isinstance(item, RecordItem) else None
