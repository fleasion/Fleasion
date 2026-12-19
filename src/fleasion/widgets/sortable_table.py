"""A table that sorts by the column clicked."""

from __future__ import annotations

from typing import override

from PySide6.QtWidgets import QTableWidget


class SortableTable(QTableWidget):
    """A sortable table whose header shows no arrow until a column is clicked.

    Its default order, set with the header's ``setSortIndicator``, then looks
    like no sorting at all, as in the scraper.
    """

    def __init__(self, rows: int, columns: int) -> None:
        super().__init__(rows, columns)
        self._column_clicked = False
        self.horizontalHeader().sectionClicked.connect(self._on_column_clicked)

    @override
    def setSortingEnabled(self, enable: bool) -> None:
        # Qt shows the arrow every time sorting is turned back on
        super().setSortingEnabled(enable)
        self.horizontalHeader().setSortIndicatorShown(enable and self._column_clicked)

    def _on_column_clicked(self) -> None:
        self._column_clicked = True
        self.horizontalHeader().setSortIndicatorShown(self.isSortingEnabled())
