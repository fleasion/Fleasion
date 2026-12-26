"""The JSON preview: which rows it shows, how they read, and what search and Advanced do."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

pytest.importorskip('PySide6')

from PySide6.QtCore import QCoreApplication, QModelIndex, QPoint, Qt
from PySide6.QtTest import QAbstractItemModelTester, QTest
from PySide6.QtWidgets import QApplication, QPushButton

from fleasion.widgets.preview.json_tree import JsonTreeWidget

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fleasion.utils.formats.json_types import JsonValue


class _Preview(JsonTreeWidget):
    """A preview that searches at once, and says what it is waiting to do."""

    @property
    def awaits_search(self) -> bool:
        return self._search_debounce.isActive()

    @property
    def awaits_relayout(self) -> bool:
        return self._relayout.isActive()

    def search(self, query: str) -> list[str]:
        self.search_input.setText(query)
        self._search_debounce.stop()
        self._do_search()
        return [node.text for node in self._search_matches]


@pytest.fixture
def preview() -> Iterator[_Preview]:
    _application = QApplication.instance() or QApplication([])
    widget = _Preview()
    QAbstractItemModelTester(
        widget.model, QAbstractItemModelTester.FailureReportingMode.Fatal, widget
    )
    yield widget
    widget.deleteLater()


def _texts(preview: _Preview, *path: int) -> list[str]:
    node = preview.model.node_at(QModelIndex())
    for row in path:
        node = node.children[row]
    return [child.text for child in node.children]


def _index(preview: _Preview, *path: int) -> QModelIndex:
    index = QModelIndex()
    for row in path:
        index = preview.model.index(row, 0, index)
    assert index.isValid()
    return index


def test_objects_and_arrays_read_as_their_first_field(preview: _Preview) -> None:
    preview.load_json(
        {
            'object': {'none': None, 'name': 'a\n  b', 'id': 1},
            'nested': {'inner': {'id': 1}},
            'objects': [{'id': 7}, {'id': 8}],
            'numbers': [1],
            'empty': [],
            'bare': {},
        }
    )
    assert _texts(preview) == [
        'object: {name: "a b"}',
        'nested: {inner: ...}',
        'objects: [2 items]: {id: 7}',
        'numbers: [1 item]: [...]',
        'empty: []',
        'bare: {}',
    ]


def test_equal_fields_share_a_row(preview: _Preview) -> None:
    preview.load_json({'b': 5, 'c': 6, 'a': 5, 'on': True, 'one': 1, 'x': {'k': 1}, 'y': {'k': 1}})
    assert _texts(preview) == ['a+b: 5', 'c: 6', 'on: true', 'one: 1', 'x+y: {k: 1}']


@pytest.mark.parametrize(('fields', 'rows'), [(250, 1), (251, 251)])
def test_large_objects_keep_their_equal_fields_apart(
    preview: _Preview, fields: int, rows: int
) -> None:
    preview.load_json({str(key): 0 for key in range(fields)})
    assert preview.model.rowCount() == rows


@pytest.mark.parametrize(
    ('data', 'texts'), [(None, []), ('a', ['"a"']), ([None, 2], ['[1]: 2']), ({}, [])]
)
def test_null_values_are_hidden(preview: _Preview, data: JsonValue, texts: list[str]) -> None:
    preview.load_json(data)
    assert _texts(preview) == texts


def test_only_folders_with_rows_to_show_can_open(preview: _Preview) -> None:
    preview.load_json(
        {
            'hidden': {'entryId': 1, 'context': 2, 'ingestionVersion': 3, 'gone': None},
            'shown': {'id': 1},
            'nulls': [None],
        }
    )
    assert [preview.model.hasChildren(_index(preview, row)) for row in range(3)] == [
        False,
        True,
        False,
    ]


def test_long_text_keeps_its_lines_and_has_a_tooltip(preview: _Preview) -> None:
    text = 'first\n    second' + '!' * 60
    preview.load_json([text, 'short'])
    assert _texts(preview) == [f'[0]: "first\nsecond{"!" * 60}"', '[1]: "short"']
    assert _index(preview, 0).data(Qt.ItemDataRole.ToolTipRole) == text
    assert _index(preview, 1).data(Qt.ItemDataRole.ToolTipRole) is None


def test_long_values_wrap_but_summaries_do_not(preview: _Preview) -> None:
    preview.resize(400, 300)
    preview.show()
    preview.load_json(['short', 'word ' * 80, {'text': 'word ' * 80}])
    QCoreApplication.processEvents()
    short, long, folder = (
        preview.tree.sizeHintForIndex(_index(preview, row)).height() for row in range(3)
    )
    assert long > 3 * short
    assert folder <= short


def test_rows_are_measured_again_once_the_width_settles(preview: _Preview) -> None:
    preview.show()
    QCoreApplication.processEvents()
    QTest.qWait(200)
    assert not preview.awaits_relayout
    preview.resize(preview.width() + 100, preview.height())
    QCoreApplication.processEvents()
    assert preview.awaits_relayout


def test_advanced_shows_boilerplate_and_keeps_rows_open(preview: _Preview) -> None:
    preview.load_json({'context': {'v': 1}, 'outer': {'entryId': 1, 'inner': {'id': 2}}, 'z': [3]})
    preview.tree.expand(_index(preview, 0))
    preview.tree.expand(_index(preview, 0, 0))

    preview.adv_checkbox.setChecked(True)
    assert _texts(preview) == ['context: {v: 1}', 'outer: {entryId: 1}', 'z: [1 item]: [...]']
    assert _texts(preview, 1) == ['entryId: 1', 'inner: {id: 2}']
    assert preview.tree.isExpanded(_index(preview, 1))
    assert preview.tree.isExpanded(_index(preview, 1, 1))
    assert not preview.tree.isExpanded(_index(preview, 0))
    assert not preview.tree.isExpanded(_index(preview, 2))

    preview.adv_checkbox.setChecked(False)
    assert preview.tree.isExpanded(_index(preview, 0, 0))


def test_advanced_keeps_rows_merged_with_boilerplate_open(preview: _Preview) -> None:
    preview.load_json({'context': {'v': {'q': 1}}, 'x': {'v': {'q': 1}}})
    preview.tree.expandAll()
    for text in ('context+x: {v: ...}', 'x: {v: ...}'):
        preview.adv_checkbox.toggle()
        assert _texts(preview) == [text]
        assert preview.tree.isExpanded(_index(preview, 0))
        assert preview.tree.isExpanded(_index(preview, 0, 0))


def test_another_document_opens_at_the_top(preview: _Preview) -> None:
    preview.show()
    preview.load_json(list(range(300)))
    preview.search('250')
    QCoreApplication.processEvents()
    preview.load_json(list(range(400)))
    QCoreApplication.processEvents()
    assert preview.tree.indexAt(QPoint(5, 5)).row() == 0
    assert preview.search_input.text() == ''


def test_expand_and_collapse_all_buttons(preview: _Preview) -> None:
    preview.load_json({'a': {'b': [1]}})
    buttons = {button.text(): button for button in preview.findChildren(QPushButton)}
    buttons['Expand All'].click()
    assert preview.tree.isExpanded(_index(preview, 0, 0))
    buttons['Collapse All'].click()
    assert not preview.tree.isExpanded(_index(preview, 0))


def test_typing_starts_a_search(preview: _Preview) -> None:
    preview.search_input.setText('a')
    assert preview.awaits_search


def test_search_reaches_closed_folders_and_wraps_around(preview: _Preview) -> None:
    preview.load_json({'a': {'deep': {'target': 1}}, 'b': ['Target']})
    assert preview.search('target') == ['deep: {target: 1}', 'target: 1', '[0]: "Target"']
    assert preview.tree.isExpanded(_index(preview, 0))
    assert preview.match_label.text() == 'Match 1 of 3'

    preview.prev_match_btn.click()
    assert preview.match_label.text() == 'Match 3 of 3'
    assert preview.tree.currentIndex() == _index(preview, 1, 0)
    assert preview.tree.isExpanded(_index(preview, 1))
    preview.next_match_btn.click()
    assert preview.tree.currentIndex() == _index(preview, 0, 0)


def test_search_survives_a_change_of_rows(preview: _Preview) -> None:
    preview.load_json({'entryId': 5, 'id': 5})
    assert preview.search('5') == ['id: 5']
    preview.adv_checkbox.setChecked(True)
    preview.next_match_btn.click()
    assert preview.tree.currentIndex().data() == 'entryId+id: 5'

    # Another document starts without matches
    preview.load_json([1])
    preview.next_match_btn.click()
    assert not preview.tree.currentIndex().isValid()


def test_search_without_matches_says_so(preview: _Preview) -> None:
    preview.load_json([1])
    assert preview.search('absent') == []
    assert preview.match_label.text() == 'No matches'
    assert preview.next_match_btn.isHidden()
    assert not preview.match_label.isHidden()
    preview.search('')
    assert preview.match_label.isHidden()
