"""The JSON preview: a JSON value as a tree, summarizing objects and arrays by their first field."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from fleasion.localization import tr
from fleasion.widgets.json_tree_model import JsonTreeModel
from fleasion.widgets.preview.json_node import AdvancedPreviewNode, PreviewNode, stable_key
from fleasion.widgets.text import style_text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fleasion.utils.formats.json_types import JsonValue
    from fleasion.widgets.json_tree_model import JsonNode

type KeyPath = tuple[str, ...]

_WRAP_MARGIN: Final = 70
"""Width kept clear of wrapped text, for the expander and padding."""

_SEARCH_DELAY_MS: Final = 300

_RELAYOUT_DELAY_MS: Final = 100
"""How long the width must hold still before every open row is measured again."""


class _WordWrapDelegate(QStyledItemDelegate):
    """Item delegate that makes rows tall enough for their wrapped text."""

    def __init__(self, tree: QTreeView, model: JsonTreeModel) -> None:
        super().__init__(tree)
        self._tree = tree
        self._model = model

    @override
    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        base = super().sizeHint(option, index)

        # Summaries of objects and arrays stay on one line
        node = self._model.node_at(index)
        if not node.is_leaf:
            return base

        column = self._tree.columnWidth(0)
        width = (column if column > _WRAP_MARGIN else option.rect.width()) - _WRAP_MARGIN
        if width <= 0:
            return base
        wrapped = option.fontMetrics.boundingRect(
            0, 0, width, 0, int(Qt.TextFlag.TextWordWrap), node.text
        )
        return QSize(base.width(), max(wrapped.height() + 8, base.height()))


class JsonTreeWidget(QWidget):
    """A JSON tree for the preview panel, with search and optional boilerplate fields."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._data: JsonValue = None
        self.model = JsonTreeModel(None, self, PreviewNode)

        # Search state, with the rows kept so that only the first search has to read them all
        self._search_rows: list[tuple[JsonNode, str]] | None = None
        self._search_matches: list[JsonNode] = []
        self._current_match_index = 0
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(_SEARCH_DELAY_MS)
        self._search_debounce.timeout.connect(self._do_search)

        self._setup_ui()

    def _setup_ui(self) -> None:
        """Setup the UI."""
        self._setup_tree()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        # Single toolbar row: search | nav buttons (hidden until search) | expand/collapse | adv | match
        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        toolbar.addWidget(QLabel(tr('ui.cache.cache_json_viewer.search')))

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            tr('ui.cache.cache_json_viewer.search_keys_and_values')
        )
        self.search_input.textChanged.connect(self._on_search_text_changed)
        toolbar.addWidget(self.search_input)

        # Navigation buttons — hidden until a search is active
        self.prev_match_btn = QPushButton(tr('ui.cache.cache_json_viewer.text'))
        self.prev_match_btn.setFixedWidth(30)
        self.prev_match_btn.setToolTip(tr('ui.cache.cache_json_viewer.previous_match'))
        self.prev_match_btn.clicked.connect(self._cycle_to_prev_match)
        self.prev_match_btn.hide()
        toolbar.addWidget(self.prev_match_btn)

        self.next_match_btn = QPushButton(tr('ui.cache.cache_json_viewer.text_2'))
        self.next_match_btn.setFixedWidth(30)
        self.next_match_btn.setToolTip(tr('ui.cache.cache_json_viewer.next_match'))
        self.next_match_btn.clicked.connect(self._cycle_to_next_match)
        self.next_match_btn.hide()
        toolbar.addWidget(self.next_match_btn)

        expand_btn = QPushButton(tr('ui.cache.cache_json_viewer.expand_all'))
        expand_btn.clicked.connect(self.tree.expandAll)
        toolbar.addWidget(expand_btn)

        collapse_btn = QPushButton(tr('ui.cache.cache_json_viewer.collapse_all'))
        collapse_btn.clicked.connect(self.tree.collapseAll)
        toolbar.addWidget(collapse_btn)

        self.adv_checkbox = QCheckBox(tr('ui.cache.cache_json_viewer.adv'))
        self.adv_checkbox.setToolTip(
            tr('ui.cache.cache_json_viewer.show_boilerplate_fields_entryid_context_etc')
        )
        self.adv_checkbox.stateChanged.connect(self._on_advanced_toggled)
        toolbar.addWidget(self.adv_checkbox)

        toolbar.addStretch()

        self.match_label = QLabel('')
        style_text(self.match_label, tone='muted', pixel_size=11)
        self.match_label.hide()
        toolbar.addWidget(self.match_label)

        layout.addLayout(toolbar)

        layout.addWidget(self.tree)

    def _setup_tree(self) -> None:
        """Create the tree, which wraps long values to the width of the pane."""
        self.tree = QTreeView()
        self.tree.setModel(self.model)
        self.tree.setHeaderHidden(True)
        self.tree.setWordWrap(True)
        self.tree.setItemDelegate(_WordWrapDelegate(self.tree, self.model))

        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        # Measure the rows again once a change of width ends (e.g. splitter moved)
        self._relayout = QTimer(self)
        self._relayout.setSingleShot(True)
        self._relayout.setInterval(_RELAYOUT_DELAY_MS)
        self._relayout.timeout.connect(self.tree.scheduleDelayedItemsLayout)

        def _schedule_relayout(_section: int, _old_size: int, _new_size: int) -> None:
            self._relayout.start()

        header.sectionResized.connect(_schedule_relayout)

    def load_json(self, data: JsonValue) -> None:
        """Load and display JSON data."""
        self._data = data
        self._show_document()
        self.tree.scrollToTop()
        self.search_input.clear()

    def _show_document(self) -> None:
        """Show the data, with or without its boilerplate fields."""
        self._search_rows = None
        self._search_matches = []
        self._current_match_index = 0
        advanced = self.adv_checkbox.isChecked()
        self.model.load(self._data, AdvancedPreviewNode if advanced else PreviewNode)

    #
    # Search
    #

    def _on_search_text_changed(self) -> None:
        """Search once typing pauses."""
        self._search_debounce.start()

    def _do_search(self) -> None:
        """Find every row holding the text, and go to the first."""
        query = self.search_input.text().lower().strip()
        self._search_matches = []
        self._current_match_index = 0
        if query:
            if self._search_rows is None:
                self._search_rows = self.model.search_snapshot()
            self._search_matches = [node for node, text in self._search_rows if query in text]

        self.prev_match_btn.setVisible(bool(self._search_matches))
        self.next_match_btn.setVisible(bool(self._search_matches))
        self.match_label.setVisible(bool(query))
        if self._search_matches:
            self._show_match(0)
        else:
            self.match_label.setText(tr('ui.cache.cache_json_viewer.no_matches'))

    def _cycle_to_next_match(self) -> None:
        """Cycle to next search match."""
        self._show_match(self._current_match_index + 1)

    def _cycle_to_prev_match(self) -> None:
        """Cycle to previous search match."""
        self._show_match(self._current_match_index - 1)

    def _show_match(self, position: int) -> None:
        """Open, center and select a match, wrapping around at either end."""
        if not self._search_matches:
            return
        self._current_match_index = position % len(self._search_matches)
        index = self.model.index_of(self._search_matches[self._current_match_index])

        # Qt measures every row between the old and new current rows, unless the old one is let go
        self.tree.setCurrentIndex(QModelIndex())

        # Open the match, then the folders above it by scrolling there
        self.tree.expand(index)
        self.tree.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.tree.setCurrentIndex(index)

        self.match_label.setText(
            tr(
                'ui.cache.cache_json_viewer.match_value_of_value',
                value0=self._current_match_index + 1,
                value1=len(self._search_matches),
            )
        )

    #
    # Boilerplate fields
    #

    def _on_advanced_toggled(self) -> None:
        """Show or hide boilerplate fields, keeping the same rows open."""
        expanded = {path for path, index in self._rows() if self.tree.isExpanded(index)}
        self._show_document()

        for path, index in self._rows():
            if path in expanded:
                self.tree.expand(index)
        self._do_search()

    def _rows(self) -> Iterator[tuple[KeyPath, QModelIndex]]:
        """Yield the keys leading to each row, and its index.

        A row is followed by those inside it if it is open once the caller asks for the next.
        """
        pending: list[tuple[KeyPath, JsonNode]] = [((), self.model.node_at(QModelIndex()))]
        while pending:
            path, node = pending.pop()
            index = self.model.index_of(node)
            if path:
                yield path, index
            if not path or self.tree.isExpanded(index):
                pending.extend(((*path, stable_key(child.key)), child) for child in node.children)
