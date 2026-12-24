from __future__ import annotations

import time
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QApplication,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QTableWidgetItem,
)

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
        while getattr(preview, '_search').running:
            app.processEvents()
        assert not preview.is_modified()
    finally:
        preview.close()


def test_searching_bolds_and_steps_through_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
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
        settle()

    def settle() -> None:
        deadline = time.monotonic() + 5
        while getattr(preview, '_search').running:
            assert time.monotonic() < deadline
            app.processEvents()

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
        settle()
        assert bold() == ['Third']
        assert not preview.is_modified()
    finally:
        preview.close()
