"""A table that sorts by the column clicked, and returns to its default order."""

from __future__ import annotations

from typing import Final

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidget

NO_SORT_COLUMN: Final = -1
"""The header's sort column while a table is in its default order."""


class SortableTable(QTableWidget):
    """A table whose columns sort up, then down, then back to the default order.

    The default order shows no arrow. Rows must be added in that order, and
    sorting by the default column must reproduce it, ties included.
    """

    def __init__(
        self,
        columns: int,
        default_column: int,
        default_order: Qt.SortOrder = Qt.SortOrder.AscendingOrder,
    ) -> None:
        super().__init__(0, columns)
        self._default_column = default_column
        self._default_order = default_order
        header = self.horizontalHeader()
        header.setSortIndicatorClearable(True)
        header.setSortIndicator(NO_SORT_COLUMN, default_order)
        header.sortIndicatorChanged.connect(self._on_sort_changed)
        header.sectionDoubleClicked.connect(self._on_fast_click)

    def _on_fast_click(self, column: int) -> None:
        # Qt reports every second fast click as a double-click, which headers
        # do not sort on, so this takes the step the click would have
        header = self.horizontalHeader()
        if header.sortIndicatorSection() != column:
            header.setSortIndicator(column, Qt.SortOrder.AscendingOrder)
        elif header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder:
            header.setSortIndicator(column, Qt.SortOrder.DescendingOrder)
        else:
            header.setSortIndicator(NO_SORT_COLUMN, self._default_order)

    def _on_sort_changed(self, column: int) -> None:
        # Clearing the arrow leaves the rows as they were. Sorting the model
        # moves them without bringing the arrow back
        if column == NO_SORT_COLUMN and self.isSortingEnabled():
            self.model().sort(self._default_column, self._default_order)
