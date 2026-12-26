"""Tree view for JSON documents, which keeps large selections fast."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QModelIndex
from PySide6.QtWidgets import QStyle, QTreeView, QWidget

if TYPE_CHECKING:
    from PySide6.QtCore import QPersistentModelIndex
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QStyleOptionViewItem

    from fleasion.widgets.json_tree_model import JsonNode, JsonTreeModel


class JsonSelectionModel(QItemSelectionModel):
    """Select a folder without also selecting the rows inside it.

    A selected folder already stands for everything below it. Qt compares selected ranges
    pairwise, asking the Python model for parents each time, so a range for every open folder
    makes a large selection take seconds.
    """

    def __init__(self, model: JsonTreeModel) -> None:
        super().__init__(model, model)
        self._json_model = model

    @override
    def select(
        self,
        selection: QItemSelection | QModelIndex | QPersistentModelIndex,
        command: QItemSelectionModel.SelectionFlag,
    ) -> None:
        # Rows selected before their folder must still be deselected along with it
        deselects = QItemSelectionModel.SelectionFlag.Deselect in command
        if isinstance(selection, QItemSelection) and selection.count() > 1 and not deselects:
            selection = self._without_nested(selection)

        super().select(selection, command)

    def covers(self, index: QModelIndex | QPersistentModelIndex) -> bool:
        """Whether a folder above the index is selected."""
        parent = index.parent()
        while parent.isValid():
            if self.isSelected(parent):
                return True
            parent = parent.parent()
        return False

    def _without_nested(self, selection: QItemSelection) -> QItemSelection:
        """Return the selection without ranges inside a folder it also selects."""
        ranges = [
            (selected, self._json_model.node_at(selected.parent()))
            for selected in map(selection.at, range(selection.count()))
        ]
        selected_ids = {
            id(child)
            for selected, folder in ranges
            for child in folder.children[selected.top() : selected.bottom() + 1]
        }

        def is_nested(folder: JsonNode | None) -> bool:
            while folder is not None:
                if id(folder) in selected_ids:
                    return True
                folder = folder.parent
            return False

        kept = QItemSelection()
        for selected, folder in ranges:
            if not is_nested(folder):
                kept.append(selected)
        return kept


class JsonTreeView(QTreeView):
    """Show a JSON document, highlighting everything a selected folder stands for."""

    def __init__(self, model: JsonTreeModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._selection = JsonSelectionModel(model)

        self.setHeaderHidden(True)
        self.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)

        # Every row is one line of text, so Qt need not measure each of them
        self.setUniformRowHeights(True)

        self.setModel(model)
        self.setSelectionModel(self._selection)

    @override
    def selectionChanged(self, selected: QItemSelection, deselected: QItemSelection) -> None:
        super().selectionChanged(selected, deselected)

        # Qt repaints only the ranges that changed, not the rows inside a changed folder
        self.viewport().update()

    @override
    def drawRow(
        self,
        painter: QPainter,
        options: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        if self._selection.covers(index):
            options.state |= QStyle.StateFlag.State_Selected
        super().drawRow(painter, options, index)
