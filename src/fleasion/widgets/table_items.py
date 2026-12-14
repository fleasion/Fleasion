"""Table items that sort on something other than their text."""

from __future__ import annotations

from typing import override

from PySide6.QtWidgets import QTableWidgetItem


class NumericSortItem(QTableWidgetItem):
    """A table item that sorts on a number instead of its display text."""

    def __init__(self, numeric_val: float, text: str) -> None:
        super().__init__(text)
        self.numeric_val = numeric_val
        """The number the item sorts on."""

    @override
    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, NumericSortItem):
            return self.numeric_val < other.numeric_val
        return super().__lt__(other)
