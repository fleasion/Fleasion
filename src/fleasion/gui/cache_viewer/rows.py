"""What the rows of the assets table are made of: the record each one shows, and its number."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStyledItemDelegate, QTableWidgetItem

from fleasion.cache.records import format_table_timestamp

if TYPE_CHECKING:
    from PySide6.QtCore import QModelIndex, QPersistentModelIndex
    from PySide6.QtWidgets import QStyleOptionViewItem

    from fleasion.cache.records import AssetRecord


TIME_TEXT_ROLE: Final = int(Qt.ItemDataRole.UserRole)
"""The item data that holds the text of a time."""


@dataclass(frozen=True, slots=True)
class Drawn:
    """What a row shows of the parts of a record that change in place."""

    cached_at: str
    content: str
    size: int


class RecordItem(QTableWidgetItem):
    """A row's name item, which carries the asset the row shows.

    The record is kept in Python, as item data would copy it on every read.
    """

    def __init__(self, text: str, record: AssetRecord, drawn: Drawn) -> None:
        super().__init__(text)
        self.record = record
        self.drawn = drawn
        """What the row was drawn from, to tell when the record changed since."""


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


class TimestampDelegate(QStyledItemDelegate):
    """Shows a time to the second in a column whose items sort by all of it."""

    @override
    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)
        option.text = index.data(TIME_TEXT_ROLE) or ''  # pyright: ignore[reportAttributeAccessIssue]


def timestamp_item(timestamp: str) -> QTableWidgetItem:
    """The item of an ISO time, which sorts by it as a number, as assets are cached in bursts."""
    try:
        seconds = datetime.fromisoformat(timestamp).replace(tzinfo=UTC).timestamp()
    except ValueError:
        seconds = 0.0
    item = QTableWidgetItem()
    item.setData(Qt.ItemDataRole.DisplayRole, seconds)
    item.setData(TIME_TEXT_ROLE, format_table_timestamp(timestamp))
    return item


def number_item() -> QTableWidgetItem:
    """The item of a row's number, which can't be selected or take keyboard focus from the row."""
    item = QTableWidgetItem()
    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemNeverHasChildren)
    return item
