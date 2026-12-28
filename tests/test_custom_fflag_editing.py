# pyright: reportPrivateUsage=false
"""Deleting, renaming and editing custom FastFlags, in the normal and the large table."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QAbstractItemModel, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLineEdit,
    QMessageBox,
    QStyleOptionViewItem,
    QTableView,
)

from fleasion.config.settings import CUSTOM_FFLAG_FIELDS
from fleasion.gui.modifications_tab import CustomFFlagEditor
from fleasion.proxy.addons.custom_fflags import CustomFFlagModifier
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fleasion.config.app_config import AppConfig
    from fleasion.config.types import HotkeyBinding
    from fleasion.proxy.master import ProxyMaster

    type EditorFactory = Callable[..., tuple[CustomFFlagEditor, AppConfig]]

_LARGE = pytest.mark.parametrize('large', [False, True], ids=['normal', 'large'])
_BINDING: HotkeyBinding = {'platform': 'linux_evdev', 'scan_code': 30, 'modifiers': 0}


@pytest.fixture
def make_editor(monkeypatch: pytest.MonkeyPatch) -> Iterator[EditorFactory]:
    app = QApplication.instance() or QApplication([])
    editors: list[CustomFFlagEditor] = []

    def build(
        flags: dict[str, str], *, large: bool, **settings: object
    ) -> tuple[CustomFFlagEditor, AppConfig]:
        if large:
            monkeypatch.setattr(CustomFFlagEditor, '_VIRTUAL_THRESHOLD', 1)
        config = config_with(custom_fflags=flags, **settings)
        proxy = cast('ProxyMaster', SimpleNamespace(refresh_custom_fflag_interception=lambda: None))
        editor = CustomFFlagEditor(config, proxy)
        editors.append(editor)
        assert editor._virtual_active is large

        # Bindings stay saved, but no test may read the real input devices
        monkeypatch.setattr(editor, '_sync_hotkeys', lambda: None)
        editor.show()
        app.processEvents()
        return editor, config

    yield build
    for editor in editors:
        editor.close()
        editor.deleteLater()
    app.processEvents()


def _table(editor: CustomFFlagEditor) -> QTableView:
    return editor._virtual_table if editor._virtual_active else editor._table


def _model(editor: CustomFFlagEditor) -> QAbstractItemModel:
    return _table(editor).model()


def _row_of(editor: CustomFFlagEditor, name: str) -> int:
    return next(
        row for row in range(_model(editor).rowCount()) if editor._row_name(row) == name
    )


def _rename(editor: CustomFFlagEditor, previous: str, name: str) -> None:
    index = _model(editor).index(_row_of(editor, previous), 0)
    assert _model(editor).setData(index, name, Qt.ItemDataRole.EditRole)


def _answer_yes(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    questions: list[bool] = []

    def ask(*_args: object, **_kwargs: object) -> QMessageBox.StandardButton:
        questions.append(True)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, 'question', ask)
    return questions


#
# Deleting while searching
#


@_LARGE
def test_deleting_all_search_results_keeps_the_other_flags(
    make_editor: EditorFactory, monkeypatch: pytest.MonkeyPatch, large: bool
) -> None:
    editor, config = make_editor(
        {'DFIntAlpha': '1', 'DFIntBeta': '2', 'FStringAlpha': 'x', 'FStringBeta': 'y'}, large=large
    )
    _answer_yes(monkeypatch)
    editor._search.setText('Alpha')
    table = _table(editor)
    table.setFocus()

    QTest.keyClick(table, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(table, Qt.Key.Key_Delete)
    QApplication.processEvents()

    assert config.settings.custom_fflags == {'DFIntBeta': '2', 'FStringBeta': 'y'}


@_LARGE
def test_flags_selected_before_a_search_are_not_deleted_while_hidden(
    make_editor: EditorFactory, monkeypatch: pytest.MonkeyPatch, large: bool
) -> None:
    editor, config = make_editor({'DFIntAlpha': '1', 'DFIntBeta': '2'}, large=large)
    _answer_yes(monkeypatch)
    _table(editor).selectAll()

    editor._search.setText('Alpha')
    editor._delete_selected()

    assert config.settings.custom_fflags['DFIntBeta'] == '2'


def test_hidden_rows_do_not_join_a_folder(make_editor: EditorFactory) -> None:
    editor, _config = make_editor({'DFIntAlpha': '1', 'DFIntBeta': '2'}, large=False)
    editor._search.setText('Alpha')
    editor._table.selectAll()

    assert editor._selected_flag_names() == ['DFIntAlpha']


def test_deleting_all_rows_of_a_large_table_still_asks_first(
    make_editor: EditorFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor, config = make_editor({'DFIntAlpha': '1', 'DFIntBeta': '2'}, large=True)
    questions = _answer_yes(monkeypatch)
    editor._virtual_table.selectAll()

    editor._delete_selected()

    assert questions == [True]
    assert config.settings.custom_fflags == {}


#
# Renaming
#


@_LARGE
def test_renaming_a_flag_keeps_its_state_keybind_and_folder(
    make_editor: EditorFactory, large: bool
) -> None:
    editor, config = make_editor(
        {'DFIntFirst': '1', 'DFIntOther': '2'},
        large=large,
        custom_fflag_disabled=['DFIntFirst'],
        custom_fflag_keybinds={'DFIntFirst': _BINDING},
        custom_fflag_folders={'Folder': ['DFIntFirst']},
    )

    _rename(editor, 'DFIntFirst', 'DFIntRenamed')
    QApplication.processEvents()

    settings = config.settings
    assert settings.custom_fflags == {'DFIntRenamed': '1', 'DFIntOther': '2'}
    assert settings.custom_fflag_disabled == ['DFIntRenamed']
    assert settings.custom_fflag_keybinds == {'DFIntRenamed': _BINDING}
    assert settings.custom_fflag_folders == {'Folder': ['DFIntRenamed']}

    # The row shows the same without reopening the tab
    row = _row_of(editor, 'DFIntRenamed')
    model = _model(editor)
    assert model.index(row, 0).data() == '    DFIntRenamed'
    assert not editor._flag_is_enabled(row)
    if editor._hotkeys_supported:
        assert model.index(row, 3).data() == editor._keybind_text(_BINDING)

    # A later edit of another flag saves the whole table again
    other = _row_of(editor, 'DFIntOther')
    assert model.setData(model.index(other, 2), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    assert settings.custom_fflag_disabled == ['DFIntOther', 'DFIntRenamed']


@_LARGE
@pytest.mark.parametrize('disabled_by_folder', [False, True])
def test_renaming_a_disabled_flag_never_sends_it_to_roblox(
    make_editor: EditorFactory, large: bool, disabled_by_folder: bool
) -> None:
    editor, config = make_editor(
        {'DFIntFirst': '1', 'DFIntOther': '2'},
        large=large,
        custom_fflags_enabled=True,
        custom_fflag_disabled=[] if disabled_by_folder else ['DFIntFirst'],
        custom_fflag_folders={'Folder': ['DFIntFirst']},
        custom_fflag_disabled_folders=['Folder'] if disabled_by_folder else [],
    )
    modifier = CustomFFlagModifier(config.settings, settings_file=config.file)
    delivered: list[set[str]] = []
    _subscription = config.settings.follow(
        None, *CUSTOM_FFLAG_FIELDS, slot=lambda: delivered.append(set(modifier.runtime_flags()))
    )
    delivered.clear()

    _rename(editor, 'DFIntFirst', 'DFIntRenamed')

    assert delivered
    assert not {'DFIntFirst', 'DFIntRenamed'} & set[str]().union(*delivered)


#
# Values of FFlag names
#


@_LARGE
def test_unusual_fflag_values_survive_edits_of_other_flags(
    make_editor: EditorFactory, large: bool
) -> None:
    flags = {
        'DFIntOther': '2',
        'FFlagFiltered': 'True;123;456',
        'FFlagLower': 'true',
        'FFlagNumber': '1',
        'FStringText': 'true',
    }
    editor, config = make_editor(flags, large=large)
    model = _model(editor)
    assert model.index(_row_of(editor, 'FFlagFiltered'), 1).data() == 'True;123;456'

    index = model.index(_row_of(editor, 'DFIntOther'), 1)
    assert model.setData(index, '3', Qt.ItemDataRole.UserRole)
    if not large:
        editor._save_table()

    saved = config.settings.custom_fflags
    assert saved['DFIntOther'] == '3'
    assert saved['FFlagFiltered'] == 'True;123;456'
    assert saved['FFlagNumber'] == '1'
    assert saved['FStringText'] == 'true'
    assert saved['FFlagLower'].lower() == 'true'


@_LARGE
def test_unusual_fflag_values_are_edited_as_text(
    make_editor: EditorFactory, large: bool
) -> None:
    editor, config = make_editor(
        {'DFIntOther': '2', 'FFlagFiltered': 'True;123', 'FFlagPlain': 'True'}, large=large
    )
    table = _table(editor)
    delegate = table.itemDelegateForColumn(1)
    option = QStyleOptionViewItem()

    plain = delegate.createEditor(
        table, option, table.model().index(_row_of(editor, 'FFlagPlain'), 1)
    )
    assert isinstance(plain, QComboBox)

    index = table.model().index(_row_of(editor, 'FFlagFiltered'), 1)
    text = delegate.createEditor(table, option, index)
    assert isinstance(text, QLineEdit)
    delegate.setEditorData(text, index)
    assert text.text() == 'True;123'

    # Each keystroke is saved as it's typed
    for value in ('True;', 'Tru', 'False;9'):
        text.setText(value)
        delegate.setModelData(text, table.model(), index)
        assert config.settings.custom_fflags['FFlagFiltered'] == value


@_LARGE
def test_renaming_keeps_an_unusual_fflag_value(make_editor: EditorFactory, large: bool) -> None:
    editor, config = make_editor(
        {'FFlagFiltered': 'True;123', 'DFIntSpeed': '360'}, large=large
    )

    _rename(editor, 'FFlagFiltered', 'DFFlagFiltered')
    assert config.settings.custom_fflags['DFFlagFiltered'] == 'True;123'

    # A number has no meaning for a flag that was just made a boolean
    _rename(editor, 'DFIntSpeed', 'FFlagSpeed')
    assert config.settings.custom_fflags['FFlagSpeed'] == 'False'


@_LARGE
def test_retyping_the_same_name_changes_nothing(make_editor: EditorFactory, large: bool) -> None:
    editor, config = make_editor(
        {'DFIntFirst': '1', 'DFIntOther': '2'},
        large=large,
        custom_fflag_folders={'Folder': ['DFIntFirst']},
    )

    # The cell shows the name indented, and the user can drop the indent
    _rename(editor, 'DFIntFirst', 'DFIntFirst')

    assert config.settings.custom_fflag_folders == {'Folder': ['DFIntFirst']}
    row = _row_of(editor, 'DFIntFirst')
    assert _model(editor).index(row, 0).data() == '    DFIntFirst'
