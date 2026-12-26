"""Item-free Qt model for JSON documents too large for a widget item per value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast, override

from PySide6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from fleasion.utils.formats.json_types import JsonValue

_LINE_BREAKS: Final = str.maketrans(
    {'\n': '\\n', '\r': '\\r', '\u2028': '\\u2028', '\u2029': '\\u2029'}
)
"""Escapes for the characters Qt would break a row's label at."""


def value_text(value: JsonValue) -> str:
    """Return how a value reads in the tree, with containers abbreviated."""
    if isinstance(value, dict):
        return '{...}'
    if isinstance(value, list):
        return '[...]'
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return str(value).lower()
    return f'"{value}"' if isinstance(value, str) else str(value)


class JsonNode:
    """One value in the document, which makes its child nodes when first asked for them."""

    __slots__ = ('_children', 'key', 'parent', 'row', 'value')

    def __init__(
        self, value: JsonValue, key: str = '', parent: JsonNode | None = None, row: int = 0
    ) -> None:
        self.value = value
        self.key = key
        self.parent = parent
        self.row = row
        self._children: list[JsonNode] | None = None

    @property
    def is_leaf(self) -> bool:
        """Whether the value is a scalar rather than an object or array."""
        return not isinstance(self.value, (dict, list))

    @property
    def text(self) -> str:
        """The row's label, with line breaks escaped."""
        text = value_text(self.value)
        label = f'{self.key}: {text}' if self.key else text
        return label.translate(_LINE_BREAKS)

    @property
    def tooltip(self) -> str | None:
        """The row's tooltip, if it has one."""
        return None

    @property
    def has_children(self) -> bool:
        """Whether there are any children, without making them."""
        return isinstance(self.value, (dict, list)) and bool(self.value)

    @property
    def child_count(self) -> int:
        """How many children there are, without making them."""
        return len(self.value) if isinstance(self.value, (dict, list)) else 0

    @property
    def children(self) -> list[JsonNode]:
        """The child nodes, in document order."""
        if self._children is None:
            self._children = [
                type(self)(value, key, self, row)
                for row, (key, value) in enumerate(self._entries())
            ]
        return self._children

    def _entries(self) -> Iterable[tuple[str, JsonValue]]:
        """Return the key and value of each child."""
        if isinstance(self.value, dict):
            return self.value.items()
        if isinstance(self.value, list):
            return ((f'[{index}]', value) for index, value in enumerate(self.value))
        return ()

    def walk(self) -> Iterator[JsonNode]:
        """Yield this node and everything below it, in document order."""
        pending: list[JsonNode] = [self]
        while pending:
            node = pending.pop()
            yield node
            pending.extend(reversed(node.children))


def _document_node(data: JsonValue, node_type: type[JsonNode]) -> JsonNode:
    """Return the node whose children are the document's top-level rows."""
    # A lone scalar has no children of its own, so it becomes the only row
    return node_type(data if isinstance(data, (dict, list)) else {'': data})


class JsonTreeModel(QAbstractItemModel):
    """Keep a JSON document in Python, materializing Qt data only for requested rows."""

    def __init__(
        self,
        data: JsonValue,
        parent: QObject | None = None,
        node_type: type[JsonNode] = JsonNode,
    ) -> None:
        super().__init__(parent)
        self._root = _document_node(data, node_type)

    def load(self, data: JsonValue, node_type: type[JsonNode]) -> None:
        """Replace the document, with the kind of node to show it through."""
        self.beginResetModel()
        self._root = _document_node(data, node_type)
        self.endResetModel()

    def node_at(self, index: QModelIndex | QPersistentModelIndex) -> JsonNode:
        """Return the node behind an index, or the document for an invalid one."""
        return cast('JsonNode', index.internalPointer()) if index.isValid() else self._root

    def index_of(self, node: JsonNode) -> QModelIndex:
        """Return the index of a node, which is invalid for the document itself."""
        return QModelIndex() if node.parent is None else self.createIndex(node.row, 0, node)

    def search_snapshot(self) -> list[tuple[JsonNode, str]]:
        """Return every row with its lowercase text, making the nodes not made yet."""
        return [(node, node.text.lower()) for node in self._root.walk() if node is not self._root]

    @staticmethod
    def leaves(nodes: Iterable[JsonNode]) -> list[JsonNode]:
        """Return each scalar at or below the nodes once, in the order first reached."""
        found = {id(leaf): leaf for node in nodes for leaf in node.walk() if leaf.is_leaf}
        return list(found.values())

    @override
    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex = QModelIndex(),  # ruff: ignore[function-call-in-parameter-default]
    ) -> QModelIndex:
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        return self.createIndex(row, column, self.node_at(parent).children[row])

    @override
    def parent(  # pyright: ignore[reportIncompatibleMethodOverride]  # Qt overloads it with QObject.parent()
        self, index: QModelIndex | QPersistentModelIndex
    ) -> QModelIndex:
        parent = self.node_at(index).parent
        return QModelIndex() if parent is None else self.index_of(parent)

    @override
    def hasChildren(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> bool:  # ruff: ignore[function-call-in-parameter-default]
        return self.node_at(parent).has_children

    @override
    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # ruff: ignore[function-call-in-parameter-default]
        return self.node_at(parent).child_count

    @override
    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # ruff: ignore[function-call-in-parameter-default]
        return 1

    @override
    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if not index.isValid():
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.node_at(index).text
        if role == Qt.ItemDataRole.ToolTipRole:
            return self.node_at(index).tooltip
        return None
