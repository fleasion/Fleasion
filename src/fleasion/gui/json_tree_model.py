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

type NodePath = tuple[int, ...]

_LINE_BREAKS: Final = str.maketrans(
    {'\n': '\\n', '\r': '\\r', '\u2028': '\\u2028', '\u2029': '\\u2029'}
)
"""Escapes for the characters Qt would break a row's label at."""


def _value_text(value: JsonValue) -> str:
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
        """The row's label, kept to one line."""
        text = _value_text(self.value)
        label = f'{self.key}: {text}' if self.key else text
        return label.translate(_LINE_BREAKS)

    @property
    def child_count(self) -> int:
        """How many children there are, without making them."""
        return len(self.value) if isinstance(self.value, (dict, list)) else 0

    @property
    def children(self) -> list[JsonNode]:
        """The child nodes, in document order."""
        if self._children is None:
            if isinstance(self.value, dict):
                entries = [(str(key), value) for key, value in self.value.items()]
            elif isinstance(self.value, list):
                entries = [(f'[{index}]', value) for index, value in enumerate(self.value)]
            else:
                entries = []
            self._children = [
                JsonNode(value, key, self, row) for row, (key, value) in enumerate(entries)
            ]
        return self._children

    def walk(self) -> Iterator[JsonNode]:
        """Yield this node and everything below it, in document order."""
        pending: list[JsonNode] = [self]
        while pending:
            node = pending.pop()
            yield node
            pending.extend(reversed(node.children))


class JsonTreeModel(QAbstractItemModel):
    """Keep a JSON document in Python, materializing Qt data only for requested rows."""

    def __init__(self, data: JsonValue, parent: QObject | None = None) -> None:
        super().__init__(parent)
        # A lone scalar has no children of its own, so it becomes the only row
        document: JsonValue = data if isinstance(data, (dict, list)) else {'': data}
        self._root = JsonNode(document)

    def node_at(self, index: QModelIndex | QPersistentModelIndex) -> JsonNode:
        """Return the node behind an index, or the document for an invalid one."""
        return cast('JsonNode', index.internalPointer()) if index.isValid() else self._root

    def index_of(self, node: JsonNode) -> QModelIndex:
        """Return the index of a node, which is invalid for the document itself."""
        return QModelIndex() if node.parent is None else self.createIndex(node.row, 0, node)

    def node_from_path(self, path: NodePath) -> JsonNode | None:
        """Follow row numbers down from the document, or return `None` if there is no such row."""
        node = self._root
        for row in path:
            if row >= node.child_count:
                return None
            node = node.children[row]
        return node if path else None

    def search_snapshot(self) -> list[tuple[NodePath, str]]:
        """Return every row's path and lowercase text as plain data for a worker thread."""
        snapshot: list[tuple[NodePath, str]] = []
        pending: list[tuple[NodePath, JsonNode]] = [((), self._root)]
        while pending:
            path, node = pending.pop()
            if path:
                snapshot.append((path, node.text.lower()))
            pending.extend(((*path, child.row), child) for child in reversed(node.children))
        return snapshot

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
        if index.isValid() and role == Qt.ItemDataRole.DisplayRole:
            return self.node_at(index).text
        return None
