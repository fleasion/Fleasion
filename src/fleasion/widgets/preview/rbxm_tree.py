"""The structure viewer: a document's instance tree and an editable table of their properties."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QEvent, QModelIndex, QObject, QPersistentModelIndex, QPoint, Qt, QTimer
from PySide6.QtGui import QKeySequence, QMouseEvent, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fleasion.cache.rbxm.class_names import CLASS_NAMES
from fleasion.localization import tr, verbatim
from fleasion.utils.qt.gui_work import GuiWork
from fleasion.widgets.text import style_text
from libfleasion import rbx

if TYPE_CHECKING:
    from collections.abc import Generator


def _tree_item(value: QTreeWidgetItem | None) -> QTreeWidgetItem:
    if value is None:
        msg = 'Expected an existing tree item'
        raise IndexError(msg)
    return value


_COPY_VALUE_ROLE = Qt.ItemDataRole.UserRole
_ROW_KIND_ROLE = Qt.ItemDataRole.UserRole + 1
_PROPERTY_NAME_ROLE = Qt.ItemDataRole.UserRole + 2

_SORTED_CLASS_NAMES: Final = sorted(CLASS_NAMES)
"""The class names in the order the class name picker lists them."""

_BYTES_FORMATS: Final = frozenset(
    {rbx.Format.BinaryString, rbx.Format.SharedString, rbx.Format.Bytecode}
)
"""The formats shown by size and content, and not edited as text."""

_SHOWN_LIMIT: Final = 500
"""How many characters of a value the properties table shows."""

_WHITESPACE: Final = re.compile(r'\s+')


# Value text


@dataclass(frozen=True, slots=True)
class ValueText:
    """A value as the properties table shows it."""

    shown: str
    """The text in the cell, cut short when long."""

    tooltip: str
    """More of the value, or empty when the cell shows all of it."""

    copied: str
    """The text Copy puts on the clipboard."""


def compact(text: str, limit: int) -> str:
    """Text with its whitespace folded, cut to `limit` characters with an ellipsis."""
    text = _WHITESPACE.sub(' ', text).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + '...'


def _bytes_text(prop: rbx.Property) -> ValueText:
    """Bytes by their size, any text they hold and their start in base64, with a hex tooltip."""
    data = prop.value
    if not isinstance(data, bytes) or not data:
        return ValueText('<empty>', '', '')
    text = prop.to_text()
    is_text = base64.b64encode(data).decode('ascii') != text
    text_preview = f' | text: {compact(text, 120)}' if is_text else ''
    b64 = base64.b64encode(data[:48]).decode('ascii')
    shown = f'<{len(data)} bytes>{text_preview} | base64: {b64}'
    return ValueText(shown, f'hex: {data[:32].hex(" ")}', text)


def value_text(prop: rbx.Property) -> ValueText:
    """A property's value as the table shows it, cut short with the rest in a tooltip."""
    if prop.format in _BYTES_FORMATS:
        return _bytes_text(prop)
    text = prop.to_text()
    shown = compact(text, _SHOWN_LIMIT)
    return ValueText(shown, text if len(text) > len(shown) else '', text)


def _label(instance: rbx.Instance) -> str:
    """An instance's name, or its class without one."""
    name = instance.get_property('Name')
    text = name.to_text() if name is not None else ''
    return text or instance.class_name


class _FullTextDelegate(QStyledItemDelegate):
    """Edits a value from all of its text, not the part a cell shows of a long one."""

    @override
    def setEditorData(self, editor: QWidget, index: QModelIndex | QPersistentModelIndex) -> None:
        full = index.data(_COPY_VALUE_ROLE)
        if isinstance(editor, QLineEdit) and isinstance(full, str):
            editor.setText(full)
            return
        super().setEditorData(editor, index)


@dataclass(slots=True)
class _PropertyRow:
    """A row of the properties table: a property, or the class name or referent before them."""

    name: str
    """The text in the name column."""

    type_name: str
    """The text in the type column."""

    text: ValueText
    """The value's text, tooltip and copied text."""

    prop: rbx.Property | None = None
    """The property the row shows, or None for the class name and referent."""


class ClassNameDialog(QDialog):
    """Searchable picker for Roblox engine class names."""

    def __init__(self, current: str = 'Folder', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr('ui.cache.rbxm_preview.choose_classname'))
        self.resize(360, 460)
        self._selected = current if current in CLASS_NAMES else 'Folder'

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('ui.cache.rbxm_preview.search_classname'))
        self.search.textChanged.connect(self._populate)
        layout.addWidget(self.search)

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(self.accept)
        layout.addWidget(self.list_widget, stretch=1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._populate('')
        matches = self.list_widget.findItems(self._selected, Qt.MatchFlag.MatchExactly)
        if matches:
            self.list_widget.setCurrentItem(matches[0])
            self.list_widget.scrollToItem(matches[0])

    def _populate(self, query: str) -> None:
        query = query.strip().lower()
        current = self.selected_class_name()
        self.list_widget.clear()
        for class_name in _SORTED_CLASS_NAMES:
            if query and query not in class_name.lower():
                continue
            self.list_widget.addItem(QListWidgetItem(class_name))
        if self.list_widget.count():
            matches = self.list_widget.findItems(current, Qt.MatchFlag.MatchExactly)
            self.list_widget.setCurrentItem(matches[0] if matches else self.list_widget.item(0))

    def selected_class_name(self) -> str:
        item = self.list_widget.currentItem() if hasattr(self, 'list_widget') else None
        if item is not None:
            return item.text()
        return self._selected


class RbxmPreviewWidget(QWidget):
    """Preview Roblox model structure and properties."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.document: rbx.Document | None = None
        """The document on show, edited in place."""
        self._item_to_instance: dict[int, rbx.Instance] = {}
        self._instance_to_item: dict[rbx.Instance, QTreeWidgetItem] = {}
        self._search = GuiWork(self)
        self._matches: list[QTreeWidgetItem] = []
        self._match_index = -1

        # Whether that match is the one last gone to, rather than one before a
        # match that was deleted or not gone to yet
        self._on_match = False
        self._dirty = False
        self._updating = False
        self._property_refresh_pending = False
        self._asset_label = ''
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        toolbar.addWidget(QLabel(tr('ui.cache.rbxm_preview.search')))

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            tr('ui.cache.rbxm_preview.search_instances_and_properties')
        )
        self.search_input.textChanged.connect(self._on_search_changed)
        toolbar.addWidget(self.search_input)

        self.prev_btn = QPushButton(tr('ui.cache.rbxm_preview.text'))
        self.prev_btn.setFixedWidth(30)
        self.prev_btn.setToolTip(tr('ui.cache.rbxm_preview.previous_match'))
        self.prev_btn.clicked.connect(self._prev_match)
        toolbar.addWidget(self.prev_btn)

        self.next_btn = QPushButton(tr('ui.cache.rbxm_preview.v'))
        self.next_btn.setFixedWidth(30)
        self.next_btn.setToolTip(tr('ui.cache.rbxm_preview.next_match'))
        self.next_btn.clicked.connect(self._next_match)
        toolbar.addWidget(self.next_btn)

        expand_btn = QPushButton(tr('ui.cache.rbxm_preview.expand_all'))
        expand_btn.clicked.connect(self.tree_expand_all)
        toolbar.addWidget(expand_btn)

        collapse_btn = QPushButton(tr('ui.cache.rbxm_preview.collapse_all'))
        collapse_btn.clicked.connect(self.tree_collapse_all)
        toolbar.addWidget(collapse_btn)

        self.copy_btn = QPushButton(tr('ui.cache.rbxm_preview.copy_value'))
        self.copy_btn.clicked.connect(self._copy_selected_value)
        toolbar.addWidget(self.copy_btn)

        self.modified_label = QLabel('')
        style_text(self.modified_label, tone='warning', pixel_size=11)
        toolbar.addWidget(self.modified_label)

        toolbar.addStretch()
        layout.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(10)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.currentItemChanged.connect(self._on_tree_selection_changed)
        self.tree.itemChanged.connect(self._on_tree_item_changed)
        self.tree.customContextMenuRequested.connect(self._show_tree_context_menu)
        self.tree.viewport().installEventFilter(self)
        left_layout.addWidget(self.tree, stretch=1)

        left_bottom = QHBoxLayout()
        self.add_child_btn = QPushButton(tr('ui.cache.rbxm_preview.text_2'))
        self.add_child_btn.setFixedWidth(34)
        self.add_child_btn.setToolTip(tr('ui.cache.rbxm_preview.add_child_to_selected_item_or_add'))
        self.add_child_btn.clicked.connect(self._add_child_from_button)
        left_bottom.addWidget(self.add_child_btn)
        left_bottom.addStretch()
        left_layout.addLayout(left_bottom)
        splitter.addWidget(left_pane)

        right_pane = QWidget()
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        self.properties_table = QTableWidget()
        self.properties_table.setColumnCount(3)
        self.properties_table.setItemDelegateForColumn(1, _FullTextDelegate(self.properties_table))
        self.properties_table.setHorizontalHeaderLabels(
            [
                tr('ui.cache.rbxm_preview.property'),
                tr('ui.cache.rbxm_preview.value'),
                tr('ui.cache.rbxm_preview.type'),
            ]
        )
        self.properties_table.setEditTriggers(
            QTableWidget.EditTrigger.DoubleClicked | QTableWidget.EditTrigger.EditKeyPressed
        )
        self.properties_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.properties_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.properties_table.setWordWrap(False)
        self.properties_table.verticalHeader().hide()
        self.properties_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.properties_table.itemChanged.connect(self._on_property_item_changed)
        self.properties_table.cellDoubleClicked.connect(self._on_property_cell_double_clicked)
        self.properties_table.customContextMenuRequested.connect(self._show_property_context_menu)
        self.copy_shortcut = QShortcut(
            QKeySequence(QKeySequence.StandardKey.Copy), self.properties_table
        )
        self.copy_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.copy_shortcut.activated.connect(self._copy_selected_value)
        self.properties_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.properties_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.showSection(2)
        right_layout.addWidget(self.properties_table, stretch=1)

        right_bottom = QHBoxLayout()

        self.add_property_btn = QPushButton(tr('ui.cache.rbxm_preview.text_2'))
        self.add_property_btn.setFixedWidth(34)
        self.add_property_btn.setToolTip(tr('ui.cache.rbxm_preview.add_property_to_selected_item'))
        self.add_property_btn.clicked.connect(lambda: self._add_property(self._current_instance()))
        right_bottom.addWidget(self.add_property_btn)
        self.summary_label = QLabel('')
        style_text(self.summary_label, tone='muted', pixel_size=11)
        right_bottom.addWidget(self.summary_label)
        right_bottom.addStretch()

        right_layout.addLayout(right_bottom)
        splitter.addWidget(right_pane)

        splitter.setSizes([220, 500])
        layout.addWidget(splitter, stretch=1)
        self._update_type_column_visibility()

    def load_bytes(self, data: bytes, asset_label: str = '') -> None:
        """Show a binary or XML document. Raises `rbx.RbxError` for anything else."""
        self.load_document(rbx.Document.read(data), asset_label, dirty=False)

    def load_document(
        self,
        document: rbx.Document,
        asset_label: str = '',
        dirty: bool = True,
    ) -> None:
        """Show a document, to edit in place, such as one edited before."""
        self.document = document
        self._asset_label = asset_label
        self._populate_tree(asset_label)
        self._update_type_column_visibility()
        self.set_dirty(dirty=dirty)

    def clear(self) -> None:
        self._search.cancel()
        self.document = None
        self._item_to_instance.clear()
        self._instance_to_item.clear()
        self._matches.clear()
        self._match_index = -1
        self.tree.clear()
        self.properties_table.setRowCount(0)
        self.search_input.clear()
        self.summary_label.clear()
        self.modified_label.clear()
        self._dirty = False
        self._asset_label = ''

    def tree_expand_all(self) -> None:
        self.tree.expandAll()

    def tree_collapse_all(self) -> None:
        self.tree.collapseAll()

    @override
    def eventFilter(self, source: QObject, event: QEvent) -> bool:
        if (
            source is self.tree.viewport()
            and event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and self.tree.itemAt(event.position().toPoint()) is None
        ):
            self.tree.clearSelection()
            self.tree.setCurrentItem(None)  # pyright: ignore[reportArgumentType]
            self.properties_table.setRowCount(0)
        return super().eventFilter(source, event)

    # The instance tree

    def _populate_tree(self, asset_label: str) -> None:
        self._search.cancel()
        self.tree.clear()
        self.properties_table.setRowCount(0)
        self._item_to_instance.clear()
        self._instance_to_item.clear()
        self._matches.clear()
        self._match_index = -1

        if self.document is None:
            return

        for root in self.document.roots:
            self._add_instance_item(None, root)
        self._asset_label = asset_label
        self._update_summary()

        if self.tree.topLevelItemCount():
            first = _tree_item(self.tree.topLevelItem(0))
            self.tree.setCurrentItem(first)
            first.setExpanded(True)
        self._on_search_changed(self.search_input.text())

    def _add_instance_item(
        self, parent: QTreeWidgetItem | None, instance: rbx.Instance
    ) -> QTreeWidgetItem:
        label = _label(instance)
        item = QTreeWidgetItem([label])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        tip = f'{instance.class_name} | referent {instance.referent}'
        item.setToolTip(0, tip if label == instance.class_name else f'{label}\n{tip}')
        self._item_to_instance[id(item)] = instance
        self._instance_to_item[instance] = item
        for child in instance.children:
            self._add_instance_item(item, child)

        # Added with its children in place, which spares the tree an update for each
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        return item

    def _on_tree_selection_changed(
        self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None
    ) -> None:
        self.properties_table.setRowCount(0)
        if current is None:
            return
        instance = self._item_to_instance.get(id(current))
        if instance is None:
            return

        # The class name and referent come first, as rows that are not properties
        class_name = instance.class_name
        referent = str(instance.referent)
        rows = [
            _PropertyRow('ClassName', 'Class', ValueText(class_name, '', class_name)),
            _PropertyRow('Referent', 'RefId', ValueText(referent, '', referent)),
        ]
        rows.extend(
            _PropertyRow(name, str(prop.format), self._value_text(prop), prop)
            for name, prop in instance.properties.items()
        )

        self.properties_table.setRowCount(len(rows))
        self._updating = True
        for row, entry in enumerate(rows):
            prop = entry.prop
            name = entry.name if prop is not None else None
            prop_item = QTableWidgetItem(entry.name)
            value_item = QTableWidgetItem(entry.text.shown)
            type_item = QTableWidgetItem(entry.type_name)
            prop_item.setData(_ROW_KIND_ROLE, 'synthetic' if row < 2 else 'property')
            value_item.setData(
                _ROW_KIND_ROLE,
                'class_name' if row == 0 else 'referent' if row == 1 else 'property',
            )
            type_item.setData(_ROW_KIND_ROLE, 'synthetic' if row < 2 else 'property')
            for item in (prop_item, value_item, type_item):
                item.setData(_PROPERTY_NAME_ROLE, name)
            value_item.setData(_COPY_VALUE_ROLE, entry.text.copied)
            if row < 2:
                prop_item.setFlags(prop_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                type_item.setFlags(type_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if row == 0:
                value_item.setToolTip(
                    tr('ui.cache.rbxm_preview.double_click_to_choose_a_roblox_classname')
                )
            if prop is None or prop.format in _BYTES_FORMATS:
                value_item.setFlags(value_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if entry.text.tooltip:
                value_item.setToolTip(entry.text.tooltip)
            self.properties_table.setItem(row, 0, prop_item)
            self.properties_table.setItem(row, 1, value_item)
            self.properties_table.setItem(row, 2, type_item)
        self._updating = False

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._updating or column != 0:
            return
        instance = self._item_to_instance.get(id(item))
        name = item.text(0).strip()
        if instance is None or name == _label(instance):
            return
        instance.set_property('Name', name)
        self._refresh_selected_properties()
        self.set_dirty(dirty=True)

    # Editing properties

    def _handle_class_name_item_changed(
        self, instance: rbx.Instance, item: QTableWidgetItem
    ) -> bool:
        if item.data(_ROW_KIND_ROLE) != 'class_name' or item.column() != 1:
            return False
        class_name = item.text().strip() or verbatim('Folder')
        if class_name not in CLASS_NAMES:
            QMessageBox.warning(
                self,
                tr('ui.cache.rbxm_preview.invalid_classname'),
                tr(
                    'ui.cache.rbxm_preview.value_is_not_a_known_roblox_classname',
                    value0=class_name,
                ),
            )
            self._refresh_selected_properties_later()
            return True
        instance.class_name = class_name
        self._refresh_tree_label(instance)
        self.set_dirty(dirty=True)
        self._refresh_selected_properties_later()
        return True

    def _property_format(self, name: str) -> rbx.Format | None:
        """The format a type name names, or None after warning that it names none."""
        fmt = rbx.Format.from_name(name)
        if fmt is None:
            # The warning lists the names that would have worked
            known = ', '.join(str(member) for member in rbx.Format)
            QMessageBox.warning(
                self,
                tr('ui.cache.rbxm_preview.invalid_property_type'),
                tr('ui.cache.rbxm_preview.value_is_not_a_known_property_type', value0=name)
                + f'\n\n{known}',
            )
        return fmt

    def _handle_property_item_changed(self, instance: rbx.Instance, item: QTableWidgetItem) -> None:
        name = item.data(_PROPERTY_NAME_ROLE)
        if item.data(_ROW_KIND_ROLE) != 'property' or not isinstance(name, str):
            return
        prop = instance.get_property(name)
        if prop is None:
            return

        column = item.column()
        if column == 0:
            # Renaming moves the value to the new name, unless that name is taken
            new_name = item.text().strip()
            if new_name and new_name != name and not self._name_taken(instance, new_name):
                instance.remove_property(name)
                instance.set_property(new_name, prop)
                self.set_dirty(dirty=True)
        elif column == 1:
            # The value's own text, applied again, is no edit, as it may round its numbers
            text = item.text()
            edited = prop.edited(text) if text != prop.to_text() else prop
            if edited != prop:
                instance.set_property(name, edited)
                self.set_dirty(dirty=True)
        elif column == 2:
            fmt = self._property_format(item.text())
            if fmt is not None and fmt is not prop.format:
                instance.set_property(name, prop.convert(fmt))
                self.set_dirty(dirty=True)
        self._refresh_tree_label(instance)
        self._refresh_selected_properties_later()

    def _name_taken(self, instance: rbx.Instance, name: str) -> bool:
        """Whether an instance already has a property of a name, after warning that it does."""
        if instance.get_property(name) is None:
            return False
        QMessageBox.warning(
            self,
            tr('ui.cache.rbxm_preview.property_exists'),
            tr(
                'ui.cache.rbxm_preview.value_already_has_a_property_named_value',
                value0=_label(instance),
                value1=name,
            ),
        )
        return True

    def _on_property_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating:
            return
        instance = self._current_instance()
        if instance is None:
            return
        if self._handle_class_name_item_changed(instance, item):
            return
        self._handle_property_item_changed(instance, item)

    def _on_property_cell_double_clicked(self, row: int, column: int) -> None:
        if row == 0 and column == 1:
            self._change_class_name(self._current_instance())

    def _change_class_name(self, instance: rbx.Instance | None) -> None:
        if instance is None:
            return
        class_name = self._choose_class_name(instance.class_name)
        if not class_name or class_name == instance.class_name:
            return
        instance.class_name = class_name
        self._refresh_tree_label(instance)
        self.set_dirty(dirty=True)
        self._refresh_selected_properties()

    # Menus. A search can finish while one is open and select a match, so their
    # actions are for the instance they were opened on

    def _show_tree_context_menu(self, position: QPoint) -> None:
        menu = QMenu(self)
        current = self.tree.itemAt(position)
        if current is not None:
            self.tree.setCurrentItem(current)
        add_child_action = menu.addAction(tr('ui.cache.rbxm_preview.add_child'))
        rename_action = menu.addAction(tr('ui.cache.rbxm_preview.rename'))
        class_action = menu.addAction(tr('ui.cache.rbxm_preview.change_classname'))
        delete_action = menu.addAction(tr('ui.cache.rbxm_preview.delete'))
        if current is None:
            rename_action.setEnabled(False)
            class_action.setEnabled(False)
            delete_action.setEnabled(False)
        document = self.document
        action = menu.exec(self.tree.viewport().mapToGlobal(position))
        menu.deleteLater()

        # A preview that was loading can replace the document meanwhile
        if self.document is not document:
            return
        if action == add_child_action:
            self._add_child(parent_item=current)
        elif action == rename_action and current is not None:
            self.tree.editItem(current, 0)
        elif action == class_action and current is not None:
            self._change_class_name(self._item_to_instance.get(id(current)))
        elif action == delete_action and current is not None:
            self._delete_instance(current)

    def _show_property_context_menu(self, position: QPoint) -> None:
        menu = QMenu(self)
        add_action = menu.addAction(tr('ui.cache.rbxm_preview.add_property'))
        copy_action = menu.addAction(tr('ui.cache.rbxm_preview.copy_value'))
        delete_action = menu.addAction(tr('ui.cache.rbxm_preview.delete'))

        row = self.properties_table.rowAt(position.y())
        if row >= 0:
            self.properties_table.selectRow(row)
        instance = self._current_instance()
        property_item = self.properties_table.item(row, 0) if row >= 0 else None
        name = property_item.data(_PROPERTY_NAME_ROLE) if property_item is not None else None
        value_item = self.properties_table.item(row, 1) if row >= 0 else None
        value = value_item.data(_COPY_VALUE_ROLE) if value_item is not None else None
        copy_action.setEnabled(isinstance(value, str))
        delete_action.setEnabled(isinstance(name, str))

        document = self.document
        action = menu.exec(self.properties_table.viewport().mapToGlobal(position))
        menu.deleteLater()
        if self.document is not document:
            return
        if action == add_action:
            self._add_property(instance)
        elif action == copy_action and isinstance(value, str):
            QApplication.clipboard().setText(value)
        elif action == delete_action and isinstance(name, str):
            self._delete_property(instance, name)

    # Adding and removing

    def _add_child_from_button(self) -> None:
        self._add_child(parent_item=self.tree.currentItem())

    def _add_child(self, parent_item: QTreeWidgetItem | None) -> None:
        if self.document is None:
            return
        class_name = self._choose_class_name('Folder')
        if not class_name:
            return
        parent = self._item_to_instance.get(id(parent_item)) if parent_item is not None else None
        instance = self.document.create(class_name, parent=parent)
        instance.set_property('Archivable', value=True)
        instance.set_property('Name', class_name)

        item = self._add_instance_item(parent_item, instance)
        item.setExpanded(True)
        self.tree.setCurrentItem(item)
        self.tree.editItem(item, 0)
        self.set_dirty(dirty=True)
        self._update_summary()

    def _choose_class_name(self, current: str = 'Folder') -> str | None:
        dialog = ClassNameDialog(current=current, parent=self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if not accepted:
            return None
        return dialog.selected_class_name()

    def _delete_instance(self, item: QTreeWidgetItem) -> None:
        if self.document is None:
            return
        instance = self._item_to_instance.get(id(item))
        if instance is None:
            return
        if (
            QMessageBox.question(
                self,
                tr('ui.cache.rbxm_preview.delete_instance'),
                tr('ui.cache.rbxm_preview.delete_value_and_its_children', value0=_label(instance)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        # A search still running would come to items that are gone
        searching = self._search.running
        self._search.cancel()

        # The tree forgets the instance and its descendants before they go
        self._forget_item(item)
        instance.destroy()
        parent_item = item.parent()
        if parent_item is None:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
        else:
            parent_item.removeChild(item)
        self.properties_table.setRowCount(0)
        self.set_dirty(dirty=True)
        self._update_summary()
        self._forget_deleted_matches()
        if searching:
            self._on_search_changed(self.search_input.text())

    def _forget_item(self, item: QTreeWidgetItem) -> None:
        instance = self._item_to_instance.pop(id(item), None)
        if instance is not None:
            self._instance_to_item.pop(instance, None)
        for index in range(item.childCount()):
            self._forget_item(_tree_item(item.child(index)))

    def _forget_deleted_matches(self) -> None:
        """Drop the matches that are no longer in the tree, staying on the same one if it is."""
        before = self._matches[: self._match_index + 1]
        kept = [item for item in before if id(item) in self._item_to_instance]
        self._on_match = self._on_match and kept[-1:] == before[-1:]
        self._match_index = len(kept) - 1
        self._matches = [item for item in self._matches if id(item) in self._item_to_instance]
        if self.search_input.text().strip():
            self._update_match_label()

    def _add_property(self, instance: rbx.Instance | None) -> None:
        if instance is None:
            return
        name, ok = QInputDialog.getText(
            self,
            tr('ui.cache.rbxm_preview.add_property'),
            tr('ui.cache.rbxm_preview.property_name'),
            text=tr('rbxm_preview.property.default_name'),
        )
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        type_name, ok = QInputDialog.getText(
            self,
            tr('ui.cache.rbxm_preview.add_property'),
            tr('ui.cache.rbxm_preview.property_type'),
            text=str(rbx.Format.String),
        )
        if not ok:
            return

        fmt = self._property_format(type_name)
        if fmt is None or self._name_taken(instance, name):
            return
        instance.set_property(name, fmt.default, format=fmt)
        self._refresh_tree_label(instance)
        self.set_dirty(dirty=True)
        self._refresh_selected_properties()

    def _delete_property(self, instance: rbx.Instance | None, name: str) -> None:
        if instance is None or not instance.remove_property(name):
            return
        self._refresh_tree_label(instance)
        self.set_dirty(dirty=True)
        self._refresh_selected_properties()

    # State

    def _current_instance(self) -> rbx.Instance | None:
        current = self.tree.currentItem()
        if current is None:
            return None
        return self._item_to_instance.get(id(current))

    def _refresh_selected_properties(self) -> None:
        self._property_refresh_pending = False
        current = self.tree.currentItem()
        self._on_tree_selection_changed(current, current)

    def _refresh_selected_properties_later(self) -> None:
        if self._property_refresh_pending:
            return
        self._property_refresh_pending = True
        QTimer.singleShot(0, self._refresh_selected_properties)

    def _refresh_tree_label(self, instance: rbx.Instance) -> None:
        item = self._instance_to_item.get(instance)
        if item is None:
            return
        self._updating = True
        item.setText(0, _label(instance))
        self._updating = False

    def _update_summary(self) -> None:
        if self.document is None:
            return
        suffix = f' | {self._asset_label}' if self._asset_label else ''
        self.summary_label.setText(
            tr(
                'ui.cache.rbxm_preview.value_roots_value_instances_value_shared_strings',
                value0=len(self.document.roots),
                value1=len(self.document),
                value2=len(self.document.shared_strings),
                value3=suffix,
            )
        )

    def set_dirty(self, *, dirty: bool) -> None:
        self._dirty = dirty
        self.modified_label.setText(tr('ui.cache.rbxm_preview.modified') if dirty else '')

    def is_modified(self) -> bool:
        return self._dirty

    def _value_text(self, prop: rbx.Property) -> ValueText:
        """A property's value as the table shows it, with a Ref labelled by what it points at."""
        if prop.format is not rbx.Format.Ref:
            return value_text(prop)
        target = self._resolve_ref(prop.value)
        return ValueText(target, target, target)

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_type_column_visibility()

    def _update_type_column_visibility(self) -> None:
        self.properties_table.horizontalHeader().showSection(2)

    def _resolve_ref(self, referent: rbx.Value) -> str:
        """A referent and the label of the instance it points at, if the document has it."""
        if not isinstance(referent, int):
            return ''
        target = self.document.get(referent) if self.document is not None else None
        if target is None:
            return str(referent)
        return f'{referent} -> {_label(target)}'

    # Searching

    def _on_search_changed(self, text: str) -> None:
        """Look for the instances with the text in their name or properties, to bold them."""
        self._search.cancel()
        query = text.strip().lower()
        if query:
            self._search.start(self._search_steps(query))
        else:
            self._show_matches([])

    def _search_steps(self, query: str) -> Generator[None]:
        """Find the matches from top to bottom, a few instances at a time to keep the GUI alive."""
        matches: list[QTreeWidgetItem] = []
        left = [self.tree.topLevelItem(index) for index in range(self.tree.topLevelItemCount())]
        left.reverse()
        while left:
            item = _tree_item(left.pop())
            if self._is_match(item, query):
                matches.append(item)
            left.extend(item.child(index) for index in reversed(range(item.childCount())))
            yield
        self._show_matches(matches)

    def _show_matches(self, matches: list[QTreeWidgetItem]) -> None:
        """Bold these matches in place of any earlier ones, and select the first.

        The selection stays where it is if the user moved on from typing the
        search, and Next then goes to the first match.
        """
        # Bolding a match changes its item, which is no edit
        self._updating = True
        try:
            for matched, items in ((False, self._matches), (True, matches)):
                for item in items:
                    font = item.font(0)
                    font.setBold(matched)
                    item.setFont(0, font)
        finally:
            self._updating = False

        self._matches = matches
        self._match_index = -1
        self._on_match = False
        if matches and not self._is_busy():
            self._match_index = 0
            self._select_match()
        self._update_match_label()

    def _is_busy(self) -> bool:
        """Whether the user is in the tree, the properties or an editor of either, or in a dialog."""
        if QApplication.activeModalWidget() not in {None, self.window()}:
            return True
        focus = QApplication.focusWidget()
        return focus is not None and any(
            view is focus or view.isAncestorOf(focus) for view in (self.tree, self.properties_table)
        )

    def _is_match(self, item: QTreeWidgetItem, query: str) -> bool:
        """Whether an instance's name, or a property as the table shows it, has the query in it."""
        if query in item.text(0).lower():
            return True
        instance = self._item_to_instance.get(id(item))
        return instance is not None and any(
            query in f'{name} {self._value_text(prop).shown} {prop.format}'.lower()
            for name, prop in instance.properties.items()
        )

    def _select_match(self) -> None:
        if not self._matches or self._match_index < 0:
            return
        item = self._matches[self._match_index]
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)
        self._on_match = True

    def _next_match(self) -> None:
        if not self._matches:
            return
        self._match_index = (self._match_index + 1) % len(self._matches)
        self._select_match()
        self._update_match_label()

    def _prev_match(self) -> None:
        if not self._matches:
            return
        if self._on_match:
            self._match_index -= 1
        self._match_index %= len(self._matches)
        self._select_match()
        self._update_match_label()

    def _update_match_label(self) -> None:
        if self.search_input.text().strip():
            if self._matches:
                self.summary_label.setText(
                    tr(
                        'ui.cache.rbxm_preview.match_value_value',
                        value0=self._match_index + 1,
                        value1=len(self._matches),
                    )
                )
            else:
                self.summary_label.setText(tr('ui.cache.rbxm_preview.no_matches'))
        elif self.document is not None:
            self.summary_label.setText(
                tr(
                    'ui.cache.rbxm_preview.value_roots_value_instances_value_shared_strings_2',
                    value0=len(self.document.roots),
                    value1=len(self.document),
                    value2=len(self.document.shared_strings),
                )
            )

    def _copy_selected_value(self) -> None:
        row = self.properties_table.currentRow()
        if row < 0:
            return
        value_item = self.properties_table.item(row, 1)
        if value_item is not None:
            copy_text = value_item.data(_COPY_VALUE_ROLE)
            QApplication.clipboard().setText(
                str(copy_text if copy_text is not None else value_item.text())
            )
