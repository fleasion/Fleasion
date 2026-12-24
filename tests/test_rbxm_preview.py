from __future__ import annotations

import gc
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QApplication,
    QInputDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QTableWidgetItem,
    QTreeWidgetItem,
)

from fleasion.widgets.preview import rbxm_tree
from fleasion.widgets.preview.rbxm_tree import RbxmPreviewWidget
from libfleasion import rbx

if TYPE_CHECKING:
    import pytest


def test_preview_preserves_service_flags_and_validates_property_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    document = rbx.Document()
    document.create('HttpService').is_service = True
    preview = RbxmPreviewWidget()
    try:
        preview.load_bytes(document.to_rbxm())
        answers = iter(['Bad', 'no_such_type', 'Frame', 'CoordinateFrame'])
        warnings: list[str] = []

        def answer(*_args: object, **_kwargs: object) -> tuple[str, bool]:
            return next(answers), True

        def warn(_parent: object, _title: str, text: str) -> None:
            warnings.append(text)

        monkeypatch.setattr(QInputDialog, 'getText', answer)
        monkeypatch.setattr(QMessageBox, 'warning', warn)
        preview.add_property_btn.click()
        assert warnings and 'no_such_type' in warnings[0]
        assert not preview.is_modified()
        preview.add_property_btn.click()
        assert preview.is_modified()
        assert preview.document is not None
        restored = rbx.Document.read(preview.document.to_rbxm())
        assert restored.roots[0].is_service
        assert 'Bad' not in restored.roots[0].properties
        assert restored.roots[0].properties['Frame'].format is rbx.Format.CFrame
    finally:
        preview.close()
        app.processEvents()


def _settle(preview: RbxmPreviewWidget) -> None:
    """Let a search that is running finish."""
    deadline = time.monotonic() + 5
    while getattr(preview, '_search').running:
        assert time.monotonic() < deadline
        QApplication.processEvents()


def _cell(preview: RbxmPreviewWidget, name: str, column: int) -> QTableWidgetItem:
    """The cell of a property's row, by the property's name."""
    table = preview.properties_table
    for row in range(table.rowCount()):
        label = table.item(row, 0)
        cell = table.item(row, column)
        if label is not None and label.text() == name and cell is not None:
            return cell
    raise KeyError(name)


def test_editing_keeps_whole_values_and_existing_properties(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    document = rbx.Document()
    part = document.create('Part')
    keypoints = [rbx.NumberSequenceKeypoint(index / 59, index) for index in range(60)]
    part.set_property('Size', rbx.NumberSequence(keypoints))
    part.set_property('A', 'first')
    part.set_property('Z', 'last')
    preview = RbxmPreviewWidget()
    warnings: list[str] = []

    def warn(_parent: object, _title: str, text: str) -> None:
        warnings.append(text)

    monkeypatch.setattr(QMessageBox, 'warning', warn)
    try:
        preview.load_bytes(document.to_rbxm())
        assert preview.document is not None
        instance = preview.document.roots[0]
        size = instance.get_property('Size')
        assert size is not None

        # The editor starts from the whole sequence, not the text the cell shows
        cell = _cell(preview, 'Size', 1)
        assert cell.text().endswith('...')
        editor = QLineEdit()
        preview.properties_table.itemDelegateForColumn(1).setEditorData(
            editor, preview.properties_table.indexFromItem(cell)
        )
        assert editor.text() == size.to_text()

        # Applying a value unchanged is no edit
        cell.setText(editor.text())
        app.processEvents()
        assert not preview.is_modified()

        # A rename onto a property the instance has is refused
        _cell(preview, 'A', 0).setText('Z')
        app.processEvents()
        assert warnings
        assert instance.get_property('A') == rbx.Property('first')
        assert instance.get_property('Z') == rbx.Property('last')

        # Searching bolds matches without editing anything
        preview.search_input.setText('Part')
        _settle(preview)
        assert not preview.is_modified()
    finally:
        preview.close()


def test_searching_bolds_and_steps_through_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    _app = QApplication.instance() or QApplication([])
    document = rbx.Document()
    model = document.create('Model')
    model.set_property('Name', 'Outer')
    for name, note in (('First', 'red'), ('Second', 'blue'), ('Third', 'Red')):
        child = document.create('Part', parent=model)
        child.set_property('Name', name)
        child.set_property('Note', note)
    preview = RbxmPreviewWidget()

    def bold() -> list[str]:
        root = preview.tree.topLevelItem(0)
        assert root is not None
        items = [root, *(root.child(index) for index in range(root.childCount()))]
        return [item.text(0) for item in items if item is not None and item.font(0).bold()]

    def search(text: str) -> None:
        preview.search_input.setText(text)
        _settle(preview)

    def current() -> str:
        item = preview.tree.currentItem()
        assert item is not None
        return item.text(0)

    try:
        preview.load_bytes(document.to_rbxm())
        summary = preview.summary_label.text()
        assert current() == 'Outer'
        assert bold() == []

        # Property values match as well as names, whatever their case
        search('red')
        assert bold() == ['First', 'Third']
        assert current() == 'First'
        search('second')
        assert bold() == ['Second']
        search('nothing here')
        assert bold() == []
        assert current() == 'Second'
        preview.search_input.clear()
        assert preview.summary_label.text() == summary

        # A search left in the box applies to the next document
        preview.search_input.setText('third')
        preview.load_bytes(document.to_rbxm())
        _settle(preview)
        assert bold() == ['Third']
        assert not preview.is_modified()
    finally:
        preview.close()


def _parts(count: int) -> bytes:
    """A folder of parts named part0 and up, each with a Note, beside a model named Other."""
    document = rbx.Document()
    folder = document.create('Folder')
    folder.set_property('Name', 'Box')
    for number in range(count):
        part = document.create('Part', parent=folder)
        part.set_property('Name', f'part{number}')
        part.set_property('Note', f'note{number}')
    document.create('Model').set_property('Name', 'Other')
    return document.to_rbxm()


def _child(item: QTreeWidgetItem, index: int) -> QTreeWidgetItem:
    child = item.child(index)
    assert child is not None
    return child


def _name(preview: RbxmPreviewWidget, *path: int) -> str:
    """The name in the document of the instance at a path of child indexes."""
    assert preview.document is not None
    instance = preview.document.roots[path[0]]
    for index in path[1:]:
        instance = instance.children[index]
    name = instance.get_property('Name')
    assert name is not None
    return name.to_text()


def test_deleting_matches_keeps_search_and_editing_working(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    _app = QApplication.instance() or QApplication([])

    def agree(*_args: object) -> QMessageBox.StandardButton:
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, 'question', agree)
    preview = RbxmPreviewWidget()
    delete = getattr(preview, '_delete_instance')
    try:
        preview.load_bytes(_parts(4))
        preview.search_input.setText('part')
        _settle(preview)
        preview.next_btn.click()
        assert '2' in preview.summary_label.text()

        # The match before the current one goes, then all of them with their folder
        root = preview.tree.topLevelItem(0)
        assert root is not None
        delete(root.child(0))
        gc.collect()
        assert [item.text(0) for item in getattr(preview, '_matches')] == ['part1', 'part2', 'part3']
        current = getattr(preview.tree, 'currentItem')
        preview.next_btn.click()
        assert current().text(0) == 'part2'

        # With the current match gone, Previous and Next go to the ones around it
        delete(root.child(1))
        preview.prev_btn.click()
        assert current().text(0) == 'part1'
        preview.next_btn.click()
        assert current().text(0) == 'part3'
        delete(root)
        del root
        gc.collect()
        preview.search_input.setText('other')
        _settle(preview)

        other = preview.tree.topLevelItem(0)
        assert other is not None and other.font(0).bold()
        other.setText(0, 'Renamed')
        assert _name(preview, 0) == 'Renamed'
    finally:
        preview.close()


def test_a_search_that_ends_does_not_interrupt_the_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    preview = RbxmPreviewWidget()
    preview.show()
    preview.activateWindow()
    assert QTest.qWaitForWindowActive(preview)
    try:
        preview.load_bytes(_parts(300))
        folder = preview.tree.topLevelItem(0)
        assert folder is not None

        # A value being typed stays, as does its instance
        preview.tree.setCurrentItem(_child(folder, 3))
        app.processEvents()
        preview.search_input.setText('part250')
        preview.properties_table.setFocus()
        preview.properties_table.editItem(_cell(preview, 'Note', 1))
        [editor] = preview.properties_table.findChildren(QLineEdit)
        editor.setText('777')
        _settle(preview)
        assert preview.tree.currentItem() is folder.child(3)
        assert editor.text() == '777'
        assert _child(folder, 250).font(0).bold()
        preview.properties_table.commitData(editor)
        preview.properties_table.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        app.processEvents()
        assert preview.document is not None
        note = preview.document.roots[0].children[3].get_property('Note')
        assert note is not None and note.to_text() == '777'

        # So does a row picked to be copied. Previous goes to the last match, and
        # Next to the first
        preview.search_input.setText('part2')
        preview.properties_table.setFocus()
        _settle(preview)
        assert preview.tree.currentItem() is folder.child(3)
        preview.prev_btn.click()
        assert preview.tree.currentItem() is folder.child(299)
        preview.next_btn.click()
        assert preview.tree.currentItem() is folder.child(2)

        # A user still in the search box is taken there at once
        preview.search_input.setFocus()
        preview.search_input.setText('part100')
        _settle(preview)
        assert preview.tree.currentItem() is folder.child(100)
    finally:
        preview.close()


def test_menu_actions_are_for_the_instance_they_were_opened_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    preview = RbxmPreviewWidget()
    preview.show()
    try:
        preview.load_bytes(_parts(10))
        folder = preview.tree.topLevelItem(0)
        assert folder is not None
        preview.tree.setCurrentItem(_child(folder, 3))
        app.processEvents()

        # The selection moves while the menu is open
        class Menu(QMenu):
            def exec(self, *_args: object) -> QAction:  # pyright: ignore[reportIncompatibleMethodOverride]
                preview.tree.setCurrentItem(_child(folder, 7))
                return self.actions()[2]

        monkeypatch.setattr(rbxm_tree, 'QMenu', Menu)
        cell = _cell(preview, 'Note', 0)
        position = preview.properties_table.visualItemRect(cell).center()
        getattr(preview, '_show_property_context_menu')(position)
        assert preview.document is not None
        parts = preview.document.roots[0].children
        assert parts[3].get_property('Note') is None
        assert parts[7].get_property('Note') is not None

        # An action for a document that was replaced meanwhile does nothing
        class LateMenu(QMenu):
            def exec(self, *_args: object) -> QAction:  # pyright: ignore[reportIncompatibleMethodOverride]
                preview.load_bytes(_parts(4))
                return self.actions()[0]

        monkeypatch.setattr(rbxm_tree, 'QMenu', LateMenu)
        getattr(preview, '_show_tree_context_menu')(QPoint(5, 5))
        getattr(preview, '_show_property_context_menu')(QPoint(5, 5))
        assert not preview.is_modified()
    finally:
        preview.close()
