"""RBXM/RBXMX structure preview widget."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, override

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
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
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fleasion.localization import tr, verbatim
from fleasion.widgets.text import style_text
from libfleasion import asset, rbx

from .rbxm_values import CODECS, ValueText, convert
from .roblox_class_names import ROBLOX_CLASS_NAME_SET, ROBLOX_CLASS_NAMES

if TYPE_CHECKING:
    from collections.abc import Callable


def _tree_item(value: QTreeWidgetItem | None) -> QTreeWidgetItem:
    if value is None:
        msg = 'Expected an existing tree item'
        raise IndexError(msg)
    return value


_COPY_VALUE_ROLE = Qt.ItemDataRole.UserRole
_ROW_KIND_ROLE = Qt.ItemDataRole.UserRole + 1
_PROP_OBJECT_ROLE = Qt.ItemDataRole.UserRole + 2


@dataclass
class PreviewProperty:
    name: str
    format: rbx.Format
    value: rbx.Value


@dataclass(slots=True)
class _PropertyRow:
    """A row of the properties table: a property, or the class name or referent before them."""

    name: str
    """The text in the name column."""

    type_name: str
    """The text in the type column."""

    text: ValueText
    """The value's text, tooltip and copied text."""

    prop: PreviewProperty | None = None
    """The property the row shows, or None for the class name and referent."""


def _new_preview_children() -> list[PreviewInstance]:
    return []


@dataclass
class PreviewInstance:
    class_name: str
    referent: str
    name: str = ''
    properties: list[PreviewProperty] = field(default_factory=list[PreviewProperty])
    children: list[PreviewInstance] = field(default_factory=_new_preview_children)
    is_service: bool = False

    def label(self) -> str:
        if self.name:
            return self.name
        return self.class_name


@dataclass
class PreviewDocument:
    roots: list[PreviewInstance]
    instances: dict[str, PreviewInstance]
    metadata: dict[str, str] = field(default_factory=dict[str, str])
    shared_strings: list[bytes] = field(default_factory=list[bytes])
    # The document this was read from, whose undecoded data an export keeps
    source: rbx.Document | None = None


class ClassNameDialog(QDialog):
    """Searchable picker for Roblox engine class names."""

    def __init__(self, current: str = 'Folder', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr('ui.cache.rbxm_preview.choose_classname'))
        self.resize(360, 460)
        self._selected = current if current in ROBLOX_CLASS_NAME_SET else 'Folder'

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
        for class_name in ROBLOX_CLASS_NAMES:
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
        self.document: PreviewDocument | None = None
        self._item_to_instance: dict[int, PreviewInstance] = {}
        self._instance_to_item: dict[int, QTreeWidgetItem] = {}
        self._matches: list[QTreeWidgetItem] = []
        self._match_index = -1
        self._dirty = False
        self._updating = False
        self._property_refresh_pending = False
        self._next_referent = 1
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
        self.add_property_btn.clicked.connect(self._add_property)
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
        """Load RBXM/RBXMX bytes into the preview."""
        self._dirty = False
        self._asset_label = asset_label
        if not asset.classify(data).is_document:
            msg = 'Data is not an RBXM/RBXMX document'
            raise ValueError(msg)
        doc = self._load_document(data)

        self.document = doc
        self._next_referent = self._compute_next_referent()
        self._populate_tree(asset_label)
        self._update_type_column_visibility()
        self.set_dirty(dirty=False)

    def load_document(
        self,
        document: PreviewDocument,
        asset_label: str = '',
        dirty: bool = True,
    ) -> None:
        """Load an existing in-memory preview document."""
        self.document = document
        self._asset_label = asset_label
        self._next_referent = self._compute_next_referent()
        self._populate_tree(asset_label)
        self._update_type_column_visibility()
        self.set_dirty(dirty=dirty)

    def clear(self) -> None:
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

    def _load_document(self, data: bytes) -> PreviewDocument:
        raw_doc = rbx.Document.read(data)
        instances: dict[str, PreviewInstance] = {}

        def convert(inst: rbx.Instance) -> PreviewInstance:
            ref = str(inst.referent)
            existing = instances.get(ref)
            if existing is not None:
                return existing
            props: list[PreviewProperty] = []
            name = ''
            for prop_name, prop in inst.properties.items():
                props.append(PreviewProperty(prop_name, prop.format, prop.value))
                if prop_name == 'Name' and isinstance(prop.value, str):
                    name = prop.value
            preview = PreviewInstance(inst.class_name, ref, name, props, is_service=inst.is_service)
            instances[ref] = preview
            preview.children = [convert(child) for child in inst.children]
            return preview

        roots = [convert(root) for root in raw_doc.roots]
        return PreviewDocument(
            roots=roots,
            instances=instances,
            metadata=raw_doc.metadata,
            shared_strings=raw_doc.shared_strings,
            source=raw_doc,
        )

    def _populate_tree(self, asset_label: str) -> None:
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

        instance_count = len(self.document.instances)
        root_count = len(self.document.roots)
        shared_count = len(self.document.shared_strings)
        suffix = f' | {asset_label}' if asset_label else ''
        self.summary_label.setText(
            tr(
                'ui.cache.rbxm_preview.value_roots_value_instances_value_shared_strings',
                value0=root_count,
                value1=instance_count,
                value2=shared_count,
                value3=suffix,
            )
        )

        if self.tree.topLevelItemCount():
            first = _tree_item(self.tree.topLevelItem(0))
            self.tree.setCurrentItem(first)
            first.setExpanded(True)
        self._on_search_changed(self.search_input.text())

    def _add_instance_item(
        self, parent: QTreeWidgetItem | None, inst: PreviewInstance
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem([inst.label()])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        if inst.referent:
            tip = f'{inst.class_name} | referent {inst.referent}'
            if inst.name:
                tip = f'{inst.name}\n{tip}'
            item.setToolTip(0, tip)
        self._item_to_instance[id(item)] = inst
        self._instance_to_item[id(inst)] = item
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        for child in inst.children:
            self._add_instance_item(item, child)
        return item

    def _on_tree_selection_changed(
        self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None
    ) -> None:
        self.properties_table.setRowCount(0)
        if current is None:
            return
        inst = self._item_to_instance.get(id(current))
        if inst is None:
            return

        # The class name and referent come first, as rows that are not properties
        rows = [
            _PropertyRow('ClassName', 'Class', ValueText(inst.class_name, '', inst.class_name)),
            _PropertyRow('Referent', 'RefId', ValueText(inst.referent, '', inst.referent)),
        ]
        rows.extend(
            _PropertyRow(prop.name, str(prop.format), self._value_texts(prop), prop)
            for prop in inst.properties
        )

        self.properties_table.setRowCount(len(rows))
        self._updating = True
        for row, entry in enumerate(rows):
            prop = entry.prop
            prop_item = QTableWidgetItem(entry.name)
            value_item = QTableWidgetItem(entry.text.shown)
            type_item = QTableWidgetItem(entry.type_name)
            prop_item.setData(_ROW_KIND_ROLE, 'synthetic' if row < 2 else 'property')
            prop_item.setData(_PROP_OBJECT_ROLE, prop)
            value_item.setData(
                _ROW_KIND_ROLE,
                'class_name' if row == 0 else 'referent' if row == 1 else 'property',
            )
            value_item.setData(_PROP_OBJECT_ROLE, prop)
            type_item.setData(_ROW_KIND_ROLE, 'synthetic' if row < 2 else 'property')
            type_item.setData(_PROP_OBJECT_ROLE, prop)
            value_item.setData(_COPY_VALUE_ROLE, entry.text.copied)
            if row < 2:
                prop_item.setFlags(prop_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                type_item.setFlags(type_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if row == 0:
                value_item.setToolTip(
                    tr('ui.cache.rbxm_preview.double_click_to_choose_a_roblox_classname')
                )
            if prop is None or not CODECS[prop.format].editable:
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
        inst = self._item_to_instance.get(id(item))
        if inst is None:
            return
        new_name = item.text(0).strip()
        inst.name = new_name
        self._set_name_property(inst, new_name)
        self._refresh_selected_properties()
        self.set_dirty(dirty=True)

    def _handle_class_name_item_changed(
        self, inst: PreviewInstance, item: QTableWidgetItem
    ) -> bool:
        if item.data(_ROW_KIND_ROLE) != 'class_name' or item.column() != 1:
            return False
        class_name = item.text().strip() or verbatim('Folder')
        if class_name not in ROBLOX_CLASS_NAME_SET:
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
        inst.class_name = class_name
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

    def _handle_property_item_changed(self, inst: PreviewInstance, item: QTableWidgetItem) -> None:
        if item.data(_ROW_KIND_ROLE) != 'property':
            return
        prop = item.data(_PROP_OBJECT_ROLE)
        if not isinstance(prop, PreviewProperty):
            return

        col = item.column()
        if col == 0:
            new_name = item.text().strip()
            if not new_name:
                self._refresh_selected_properties_later()
                return
            prop.name = new_name
            if new_name == 'Name':
                inst.name = CODECS[prop.format].show(prop.value)
                self._refresh_tree_label(inst)
            self.set_dirty(dirty=True)
        elif col == 1:
            prop.value = CODECS[prop.format].parse(item.text(), prop.value)
            if prop.name == 'Name':
                inst.name = CODECS[prop.format].show(prop.value)
                self._refresh_tree_label(inst)
            self.set_dirty(dirty=True)
            self._refresh_selected_properties_later()
            return
        elif col == 2:
            fmt = self._property_format(item.text())
            if fmt is not None and fmt is not prop.format:
                prop.value = convert(prop.value, prop.format, fmt)
                prop.format = fmt
                self.set_dirty(dirty=True)
        self._refresh_selected_properties_later()

    def _on_property_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating:
            return
        inst = self._current_instance()
        if inst is None:
            return
        if self._handle_class_name_item_changed(inst, item):
            return
        self._handle_property_item_changed(inst, item)

    def _on_property_cell_double_clicked(self, row: int, column: int) -> None:
        if row == 0 and column == 1:
            self._change_current_class_name()

    def _change_current_class_name(self) -> None:
        inst = self._current_instance()
        if inst is None:
            return
        class_name = self._choose_class_name(inst.class_name)
        if not class_name or class_name == inst.class_name:
            return
        inst.class_name = class_name
        self.set_dirty(dirty=True)
        self._refresh_selected_properties()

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
        action = menu.exec(self.tree.viewport().mapToGlobal(position))
        if action == add_child_action:
            self._add_child(parent_item=current)
        elif action == rename_action and current is not None:
            self.tree.editItem(current, 0)
        elif action == class_action and current is not None:
            self._change_current_class_name()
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
        property_item = self.properties_table.item(row, 0) if row >= 0 else None
        kind = property_item.data(_ROW_KIND_ROLE) if property_item is not None else None
        delete_action.setEnabled(kind == 'property')

        action = menu.exec(self.properties_table.viewport().mapToGlobal(position))
        if action == add_action:
            self._add_property()
        elif action == copy_action:
            self._copy_selected_value()
        elif action == delete_action and row >= 0:
            self._delete_property(row)

    def _add_child_from_button(self) -> None:
        self._add_child(parent_item=self.tree.currentItem())

    def _add_child(self, parent_item: QTreeWidgetItem | None) -> None:
        if self.document is None:
            return
        class_name = self._choose_class_name('Folder')
        if not class_name:
            return
        referent = self._new_referent()
        inst = PreviewInstance(
            class_name=class_name,
            referent=referent,
            name=class_name,
            properties=[
                PreviewProperty('Archivable', rbx.Format.Bool, value=True),
                PreviewProperty('Name', rbx.Format.String, class_name),
            ],
        )

        parent = self._item_to_instance.get(id(parent_item)) if parent_item is not None else None
        if parent is None:
            self.document.roots.append(inst)
        else:
            parent.children.append(inst)
        self.document.instances[referent] = inst

        item = self._add_instance_item(parent_item, inst)
        item.setExpanded(True)
        self.tree.setCurrentItem(item)
        self.tree.editItem(item, 0)
        self.set_dirty(dirty=True)
        self._update_summary()

    def _choose_class_name(self, current: str = 'Folder') -> str | None:
        dialog = ClassNameDialog(current=current, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.selected_class_name()

    def _delete_instance(self, item: QTreeWidgetItem) -> None:
        if self.document is None:
            return
        inst = self._item_to_instance.get(id(item))
        if inst is None:
            return
        if (
            QMessageBox.question(
                self,
                tr('ui.cache.rbxm_preview.delete_instance'),
                tr('ui.cache.rbxm_preview.delete_value_and_its_children', value0=inst.label()),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        parent_item = item.parent()
        parent_inst = (
            self._item_to_instance.get(id(parent_item)) if parent_item is not None else None
        )
        if parent_inst is None:
            self.document.roots = [root for root in self.document.roots if root is not inst]
        else:
            parent_inst.children = [child for child in parent_inst.children if child is not inst]
        self._remove_instance_refs(inst)

        if parent_item is None:
            index = self.tree.indexOfTopLevelItem(item)
            self.tree.takeTopLevelItem(index)
        else:
            parent_item.removeChild(item)
        self.properties_table.setRowCount(0)
        self.set_dirty(dirty=True)
        self._update_summary()

    def _add_property(self) -> None:
        inst = self._current_instance()
        if inst is None:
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
        if fmt is None:
            return
        inst.properties.append(PreviewProperty(name, fmt, fmt.default))
        if name == 'Name':
            inst.name = CODECS[fmt].show(fmt.default)
            self._refresh_tree_label(inst)
        self.set_dirty(dirty=True)
        self._refresh_selected_properties()

    def _delete_property(self, row: int) -> None:
        inst = self._current_instance()
        if inst is None:
            return
        item = self.properties_table.item(row, 0)
        prop = item.data(_PROP_OBJECT_ROLE) if item is not None else None
        if not isinstance(prop, PreviewProperty):
            return
        inst.properties = [p for p in inst.properties if p is not prop]
        if prop.name == 'Name':
            inst.name = ''
            self._refresh_tree_label(inst)
        self.set_dirty(dirty=True)
        self._refresh_selected_properties()

    def _current_instance(self) -> PreviewInstance | None:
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

    def _refresh_tree_label(self, inst: PreviewInstance) -> None:
        item = self._instance_to_item.get(id(inst))
        if item is None:
            return
        self._updating = True
        item.setText(0, inst.label())
        self._updating = False

    def _set_name_property(self, inst: PreviewInstance, name: str) -> None:
        for prop in inst.properties:
            if prop.name == 'Name':
                prop.format = rbx.Format.String
                prop.value = name
                return
        inst.properties.append(PreviewProperty('Name', rbx.Format.String, name))

    def _remove_instance_refs(self, inst: PreviewInstance) -> None:
        if self.document is None:
            return
        self.document.instances.pop(inst.referent, None)
        for child in inst.children:
            self._remove_instance_refs(child)

    def _new_referent(self) -> str:
        while str(self._next_referent) in (self.document.instances if self.document else {}):
            self._next_referent += 1
        referent = str(self._next_referent)
        self._next_referent += 1
        return referent

    def _compute_next_referent(self) -> int:
        if self.document is None:
            return 1
        values: list[int] = []
        for ref in self.document.instances:
            try:
                values.append(int(ref))
            except ValueError:
                continue
        return (max(values) + 1) if values else 1

    def _update_summary(self) -> None:
        if self.document is None:
            return
        suffix = f' | {self._asset_label}' if self._asset_label else ''
        self.summary_label.setText(
            tr(
                'ui.cache.rbxm_preview.value_roots_value_instances_value_shared_strings',
                value0=len(self.document.roots),
                value1=len(self.document.instances),
                value2=len(self.document.shared_strings),
                value3=suffix,
            )
        )

    def set_dirty(self, *, dirty: bool) -> None:
        self._dirty = dirty
        self.modified_label.setText(tr('ui.cache.rbxm_preview.modified') if dirty else '')

    def is_modified(self) -> bool:
        return self._dirty

    def export_rbxm_bytes(self, document: PreviewDocument | None = None) -> bytes:
        """Serialize the current edited preview as binary RBXM bytes."""
        return self._to_rbx_document(document).to_rbxm()

    def export_rbxmx_bytes(self, document: PreviewDocument | None = None) -> bytes:
        """Serialize the current edited preview as RBXMX XML bytes."""
        return self._to_rbx_document(document).to_rbxmx()

    def _to_rbx_document(self, document: PreviewDocument | None = None) -> rbx.Document:
        source_doc = document or self.document
        if source_doc is None:
            msg = 'No RBXM/RBXMX document is loaded'
            raise ValueError(msg)

        doc = rbx.Document()
        doc.metadata = list(source_doc.metadata.items())
        if source_doc.source is not None:
            doc.copy_unknown_data(source_doc.source)

        # Every instance exists before any property, so Refs can find theirs
        created: dict[str, rbx.Instance] = {}
        pairs: list[tuple[PreviewInstance, rbx.Instance]] = []

        def create(inst: PreviewInstance, parent: rbx.Instance | None) -> None:
            instance = doc.create(inst.class_name or 'Folder', parent=parent)
            instance.is_service = inst.is_service
            created[inst.referent] = instance
            pairs.append((inst, instance))
            for child in inst.children:
                create(child, instance)

        for root in source_doc.roots:
            create(root, None)

        def mapped(referent: int | None) -> int | None:
            # A Ref to an instance outside the document is written empty
            target = created.get(str(referent)) if referent is not None else None
            return target.referent if target is not None else None

        for inst, instance in pairs:
            for prop in inst.properties:
                value = self._exported_value(prop, mapped)
                try:
                    instance.set_property(prop.name, value, format=prop.format)
                except (TypeError, OverflowError, ValueError) as exc:
                    msg = f'Property {prop.name} cannot be saved as {prop.format}: {exc}'
                    raise ValueError(msg) from exc
        return doc

    @staticmethod
    def _exported_value(
        prop: PreviewProperty, mapped: Callable[[int | None], int | None]
    ) -> rbx.Value:
        """The value to write, with the referents it holds renumbered for the new document."""
        value = prop.value
        if prop.format == rbx.Format.Ref and (value is None or isinstance(value, int)):
            return mapped(value)
        if isinstance(value, rbx.Content) and value.is_object and not value.external:
            return rbx.Content.from_object(mapped(value.referent))
        return value

    def _value_texts(self, prop: PreviewProperty) -> ValueText:
        """The text to show for a property's value, a tooltip, and the text to copy."""
        value = prop.value
        if prop.format is rbx.Format.Ref and (value is None or isinstance(value, int)):
            target = self._resolve_ref(value)
            return ValueText(target, target, target)
        return CODECS[prop.format].describe(value)

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_type_column_visibility()

    def _update_type_column_visibility(self) -> None:
        self.properties_table.horizontalHeader().showSection(2)

    def _resolve_ref(self, referent: int | None) -> str:
        """A referent and the label of the instance it points at, if the document has it."""
        if referent is None:
            return ''
        ref = str(referent)
        target = self.document.instances.get(ref) if self.document is not None else None
        if target is None:
            return ref
        return f'{ref} -> {target.label()}'

    def _on_search_changed(self, text: str) -> None:
        query = text.strip().lower()
        self._matches = []
        self._match_index = -1

        def walk(item: QTreeWidgetItem) -> None:
            inst = self._item_to_instance.get(id(item))
            haystack = item.text(0)
            if inst is not None:
                for prop in inst.properties:
                    shown = self._value_texts(prop).shown
                    haystack += f' {prop.name} {shown} {prop.format}'
            matched = bool(query and query in haystack.lower())
            font = item.font(0)
            font.setBold(matched)
            item.setFont(0, font)
            if matched:
                self._matches.append(item)
            for i in range(item.childCount()):
                walk(_tree_item(item.child(i)))

        for i in range(self.tree.topLevelItemCount()):
            walk(_tree_item(self.tree.topLevelItem(i)))

        if query and self._matches:
            self._match_index = 0
            self._select_match()
        self._update_match_label()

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

    def _next_match(self) -> None:
        if not self._matches:
            return
        self._match_index = (self._match_index + 1) % len(self._matches)
        self._select_match()
        self._update_match_label()

    def _prev_match(self) -> None:
        if not self._matches:
            return
        self._match_index = (self._match_index - 1) % len(self._matches)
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
                    value1=len(self.document.instances),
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
