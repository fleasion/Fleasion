"""The JSON viewer's tree: rows are made on demand, yet selection and search see all of them."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

pytest.importorskip('PySide6')

from PySide6.QtCore import QCoreApplication, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtTest import QAbstractItemModelTester, QTest
from PySide6.QtWidgets import QApplication

from fleasion.gui.json_tree_model import JsonNode, JsonTreeModel
from fleasion.gui.json_tree_view import JsonSelectionModel
from fleasion.gui.json_viewer import JsonTreeViewer

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fleasion.utils.formats.json_types import JsonValue

SEARCH_TIMEOUT_MS = 5000
DOCUMENT: JsonValue = {
    'Sounds': {'Hit': '11', 'Reload': ['12', 13, 1.5]},
    'Links': {'Red': 'https://example.com/red.png'},
    'Empty': {},
    'Off': False,
    'Nothing': None,
}


class _Viewer(JsonTreeViewer):
    """A viewer that keeps what it imports."""

    def __init__(self, data: JsonValue) -> None:
        self.imported: list[int | str] = []
        super().__init__(None, data, 'test', self.imported.extend, self.imported.append)

    def select(self, *path: int) -> None:
        node = self.model.node_from_path(path)
        assert node is not None
        self.tree.selectionModel().select(
            self.model.index_of(node), QItemSelectionModel.SelectionFlag.Select
        )

    def import_ids(self) -> list[int | str]:
        self.on_import_ids(self._get_selected_values())
        return self.imported

    def search(self, query: str) -> list[str]:
        self.search_input.setText(query)
        self._search_debounce.stop()
        self._do_search()
        worker = self._search_worker
        assert worker is not None and worker.wait(SEARCH_TIMEOUT_MS)
        QCoreApplication.processEvents()
        return [node.text for node in self._search_matches]

    def selected_text(self) -> list[str]:
        return [self.model.node_at(index).text for index in self.tree.selectedIndexes()]


@pytest.fixture
def viewer() -> Iterator[_Viewer]:
    _application = QApplication.instance() or QApplication([])
    dialog = _Viewer(DOCUMENT)
    yield dialog
    dialog.close()
    dialog.deleteLater()


def _texts(node: JsonNode) -> list[str]:
    return [child.text for child in node.children]


def test_model_follows_qt_rules() -> None:
    model = JsonTreeModel(DOCUMENT)
    QAbstractItemModelTester(model, QAbstractItemModelTester.FailureReportingMode.Fatal)
    assert model.rowCount() == 5
    assert not model.index(5, 0).isValid()


def test_rows_read_as_before() -> None:
    root = JsonNode(DOCUMENT)
    assert _texts(root) == [
        'Sounds: {...}',
        'Links: {...}',
        'Empty: {...}',
        'Off: false',
        'Nothing: null',
    ]
    assert _texts(root.children[0].children[1]) == ['[0]: "12"', '[1]: 13', '[2]: 1.5']


@pytest.mark.parametrize(
    ('data', 'texts'),
    [('5', ['"5"']), (None, ['null']), ([], []), ([7], ['[0]: 7'])],
)
def test_document_need_not_be_an_object(data: JsonValue, texts: list[str]) -> None:
    model = JsonTreeModel(data)
    assert _texts(model.node_at(QModelIndex())) == texts


def test_paths_outside_the_document_are_refused() -> None:
    model = JsonTreeModel(DOCUMENT)
    assert model.node_from_path(()) is None
    assert model.node_from_path((9,)) is None
    assert model.node_from_path((3, 0)) is None


def test_opening_makes_only_the_rows_in_view(monkeypatch: pytest.MonkeyPatch) -> None:
    _application = QApplication.instance() or QApplication([])
    made = 0
    make = JsonNode.__init__

    def counted(
        node: JsonNode,
        value: JsonValue,
        key: str = '',
        parent: JsonNode | None = None,
        row: int = 0,
    ) -> None:
        nonlocal made
        made += 1
        make(node, value, key, parent, row)

    monkeypatch.setattr(JsonNode, '__init__', counted)
    dialog = _Viewer({str(group): dict.fromkeys(map(str, range(500)), '1') for group in range(20)})
    dialog.show()
    QCoreApplication.processEvents()
    assert made <= 21
    dialog.close()
    dialog.deleteLater()


def test_closed_parent_selects_everything_below_it_once(viewer: _Viewer) -> None:
    viewer.select(0)
    viewer.select(0, 0)
    viewer.select(1)
    assert viewer.import_ids() == [11, 12, 13, 'https://example.com/red.png']


def test_search_opens_parents_and_cycles_through_matches(viewer: _Viewer) -> None:
    assert viewer.search('1') == ['Hit: "11"', '[0]: "12"', '[1]: 13', '[2]: 1.5']
    assert viewer.selected_text() == ['Hit: "11"']
    for path in ((0,), (0, 1)):
        node = viewer.model.node_from_path(path)
        assert node is not None and viewer.tree.isExpanded(viewer.model.index_of(node))
    viewer.next_match_btn.click()
    assert viewer.selected_text() == ['[0]: "12"']
    viewer.prev_match_btn.click()
    viewer.prev_match_btn.click()
    assert viewer.selected_text() == ['[2]: 1.5']


def test_search_without_matches_clears_the_selection(viewer: _Viewer) -> None:
    viewer.select(0)
    assert viewer.search('absent') == []
    assert viewer.selected_text() == []
    assert not viewer.next_match_btn.isEnabled()


def test_line_breaks_stay_on_one_row() -> None:
    root = JsonNode({'a\nb': 'one\r\ntwo\u2028three'})
    assert _texts(root) == ['a\\nb: "one\\r\\ntwo\\u2028three"']
    assert root.children[0].value == 'one\r\ntwo\u2028three'


def test_selecting_all_open_rows_keeps_only_the_outermost(viewer: _Viewer) -> None:
    viewer.tree.expandAll()
    viewer.tree.selectAll()
    assert viewer.selected_text() == _texts(viewer.model.node_at(QModelIndex()))
    assert viewer.import_ids() == [11, 12, 13, 'https://example.com/red.png']

    # The rows inside a selected folder still draw as selected
    selection = viewer.tree.selectionModel()
    assert isinstance(selection, JsonSelectionModel)
    hit = viewer.model.node_from_path((0, 0))
    assert hit is not None and selection.covers(viewer.model.index_of(hit))


def test_shift_selection_from_inside_a_folder_keeps_its_rows(viewer: _Viewer) -> None:
    viewer.tree.expandAll()
    reload = viewer.model.node_from_path((0, 1))
    assert reload is not None
    viewer.tree.setCurrentIndex(viewer.model.index_of(reload))

    # From Reload over its three values, then on to Links
    for _ in range(4):
        QTest.keyClick(viewer.tree, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert sorted(viewer.selected_text()) == ['Links: {...}', 'Reload: [...]']
    assert viewer.import_ids() == [12, 13, 'https://example.com/red.png']
