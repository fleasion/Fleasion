"""Editing rules in the Replacer tab: dialogs, the edit form, dragging and unreadable files."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from config_fakes import config_with
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QMenu,
    QMessageBox,
    QPushButton,
    QTextEdit,
)

from fleasion.gui import replacer_tab as replacer_module
from fleasion.gui.replacer_tab import ReplacerTab
from fleasion.localization import set_language, tr
from fleasion.widgets.type_filter_popup import CategoryFilterPopup

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fleasion.config.app_config import AppConfig
    from fleasion.utils.formats.json_types import JsonObject, JsonValue


def _profile(name: str, *ids: JsonValue, **fields: JsonValue) -> JsonObject:
    return {'name': name, 'replace_ids': list(ids), 'mode': 'id', 'enabled': True, **fields}


@pytest.fixture
def config() -> AppConfig:
    config = config_with()
    config.profiles.set_rules(config.profiles.shown, [_profile('first', 1), _profile('second', 2)])
    return config


@pytest.fixture
def tab(config: AppConfig) -> Iterator[ReplacerTab]:
    app = cast('QApplication', QApplication.instance() or QApplication([]))
    tab = ReplacerTab(config)
    tab.resize(900, 700)
    tab.show()
    app.processEvents()
    yield tab
    tab.close()
    tab.deleteLater()
    app.processEvents()


@pytest.fixture(autouse=True)
def warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    shown: list[str] = []

    def record(_parent: object, _title: str, text: str) -> None:
        shown.append(text)

    monkeypatch.setattr(QMessageBox, 'warning', record)
    monkeypatch.setattr(QMessageBox, 'critical', record)
    return shown


def _select(tab: ReplacerTab, path: tuple[int, ...]) -> None:
    tab.tree.clearSelection()
    item = tab._item_for_path(path)  # pyright: ignore[reportPrivateUsage]
    assert item is not None
    item.setSelected(True)


def _shape(rules: list[JsonValue]) -> list[object]:
    shape: list[object] = []
    for rule in rules:
        assert isinstance(rule, dict)
        children = rule.get('children')
        shape.append(_shape(children) if isinstance(children, list) else rule['name'])
    return shape


def _rules(config: AppConfig, name: str | None = None) -> list[JsonObject]:
    rules = config.profiles.rules(name or config.profiles.shown)
    return cast('list[JsonObject]', list(rules))


#
# The edit form
#


def test_updating_a_loaded_rule_keeps_its_filters_and_unknown_fields(
    config: AppConfig, tab: ReplacerTab
) -> None:
    source = config.profiles.folder / 'sound.ogg'
    source.write_bytes(b'x')
    rule = _profile('song', 5, mode='local', local_path=str(source), filters={'min_seconds': 3})
    rule['note'] = 'mine'
    config.profiles.set_rules(config.profiles.shown, [rule])
    tab._refresh_tree()  # pyright: ignore[reportPrivateUsage]
    _select(tab, (0,))

    tab._load_selected()  # pyright: ignore[reportPrivateUsage]
    tab.replace_entry.setText('5, 6')
    tab._update_selected()  # pyright: ignore[reportPrivateUsage]

    (updated,) = _rules(config)
    assert updated['replace_ids'] == [5, 6]
    assert updated['filters'] == {'min_seconds': 3}
    assert updated['note'] == 'mine'


def test_updating_to_another_kind_of_replacement_drops_the_old_one(
    config: AppConfig, tab: ReplacerTab
) -> None:
    config.profiles.set_rules(
        config.profiles.shown, [_profile('song', 5, mode='local', local_path='/sound.ogg')]
    )
    tab._refresh_tree()  # pyright: ignore[reportPrivateUsage]
    _select(tab, (0,))
    tab._load_selected()  # pyright: ignore[reportPrivateUsage]
    tab.replacement_entry.setText('77')

    tab._update_selected()  # pyright: ignore[reportPrivateUsage]

    (updated,) = _rules(config)
    assert updated['with_id'] == 77
    assert updated['mode'] == 'id'
    assert 'local_path' not in updated


def test_asset_uris_are_read_as_ids(
    config: AppConfig, tab: ReplacerTab, warnings: list[str]
) -> None:
    tab.replace_entry.setText('rbxassetid://11, 12')
    tab.replacement_entry.setText('rbxassetid://123')

    tab._add_rule()  # pyright: ignore[reportPrivateUsage]

    assert not warnings
    added = _rules(config)[-1]
    assert added['replace_ids'] == [11, 12]
    assert (added['mode'], added['with_id']) == ('id', 123)


def test_default_names_follow_the_language(config: AppConfig, tab: ReplacerTab) -> None:
    set_language('de')
    try:
        tab.replace_entry.setText('11')
        tab._add_rule()  # pyright: ignore[reportPrivateUsage]
        assert _rules(config)[-1]['name'] == tr('replacer.profile.default_name', index=3)
        assert _rules(config)[-1]['name'] != 'Profile 3'
    finally:
        set_language('en')


#
# The asset ID dialog
#


def _open_ids(tab: ReplacerTab, path: tuple[int, ...]) -> QDialog:
    before = set(tab.findChildren(QDialog))
    tab._edit_asset_ids(path)  # pyright: ignore[reportPrivateUsage]
    (dialog,) = set(tab.findChildren(QDialog)) - before
    return dialog


def _press(dialog: QDialog, text: str) -> None:
    (button,) = [button for button in dialog.findChildren(QPushButton) if button.text() == text]
    button.click()


def _ids_box(dialog: QDialog) -> QTextEdit:
    return dialog.findChildren(QTextEdit)[0]


def test_asset_ids_are_saved_to_the_config_they_were_opened_from(
    config: AppConfig, tab: ReplacerTab
) -> None:
    opened_from = config.profiles.shown
    config.profiles.create('Other')
    config.profiles.set_rules('Other', [_profile('other', 9)])
    dialog = _open_ids(tab, (0,))
    _ids_box(dialog).setPlainText('41\n42')

    tab._on_config_select('Other')  # pyright: ignore[reportPrivateUsage]
    _press(dialog, tr('ui.gui.replacer_config.save_and_close'))

    assert _rules(config, 'Other')[0]['replace_ids'] == [9]
    assert _rules(config, opened_from)[0]['replace_ids'] == [41, 42]


def test_asset_ids_follow_a_profile_that_moved(config: AppConfig, tab: ReplacerTab) -> None:
    dialog = _open_ids(tab, (1,))
    _ids_box(dialog).setPlainText('42')
    config.profiles.set_rules(config.profiles.shown, [_profile('second', 2), _profile('first', 1)])

    _press(dialog, tr('ui.gui.replacer_config.save_and_close'))

    assert [rule['replace_ids'] for rule in _rules(config)] == [[42], [1]]


def test_asset_ids_of_a_removed_profile_are_not_saved_to_another(
    config: AppConfig, tab: ReplacerTab, warnings: list[str]
) -> None:
    dialog = _open_ids(tab, (0,))
    _ids_box(dialog).setPlainText('42')
    config.profiles.set_rules(config.profiles.shown, [_profile('second', 2)])

    _press(dialog, tr('ui.gui.replacer_config.save_and_close'))

    assert [rule['replace_ids'] for rule in _rules(config)] == [[2]]
    assert len(warnings) == 1
    assert dialog.isVisible()


def test_each_asset_id_dialog_has_its_own_asset_types_popup(tab: ReplacerTab) -> None:
    first, second = _open_ids(tab, (0,)), _open_ids(tab, (1,))
    for dialog in (first, second):
        tab._dialog_asset_types_popup_last_closed = 0.0  # pyright: ignore[reportPrivateUsage]
        _press(dialog, tr('ui.gui.replacer_config.asset_types'))
        for popup in tab.findChildren(CategoryFilterPopup):
            popup.close()

    (popup,) = second.findChildren(CategoryFilterPopup)
    popup.filters_changed.emit({3})

    assert _ids_box(first).toPlainText() == '1'
    assert _ids_box(second).toPlainText() == '2\nAudio'


def test_a_closed_asset_id_dialog_is_deleted(tab: ReplacerTab) -> None:
    dialog = _open_ids(tab, (0,))
    _press(dialog, tr('ui.gui.replacer_config.cancel'))
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert not tab.findChildren(QDialog)


def test_a_closed_context_menu_is_deleted(
    tab: ReplacerTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Menu(QMenu):
        def exec(self, *_args: object) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
            return

    monkeypatch.setattr(replacer_module, 'QMenu', _Menu)
    item = tab._item_for_path((0,))  # pyright: ignore[reportPrivateUsage]
    assert item is not None
    tab._show_context_menu(tab.tree.visualItemRect(item).center())  # pyright: ignore[reportPrivateUsage]
    assert tab.findChildren(_Menu)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert not tab.findChildren(_Menu)


#
# Unreadable configs
#


def test_an_edit_to_an_unreadable_config_is_refused_with_a_message(
    config: AppConfig, tab: ReplacerTab, warnings: list[str]
) -> None:
    path = config.profiles.path(config.profiles.shown)
    path.write_text('{"replacement_rules": [', encoding='utf-8')
    history = len(tab.undo_manager.history)
    tab.replace_entry.setText('11')

    tab._add_rule()  # pyright: ignore[reportPrivateUsage]

    assert path.read_text(encoding='utf-8') == '{"replacement_rules": ['
    assert len(tab.undo_manager.history) == history
    assert tab.replace_entry.text() == '11'
    assert len(warnings) == 1
    assert path.name in warnings[0]


def test_duplicating_an_unreadable_config_shows_a_message(
    config: AppConfig, tab: ReplacerTab, warnings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = config.profiles.path(config.profiles.shown)
    path.write_text('{"replacement_rules": [', encoding='utf-8')

    def name(*_args: object) -> tuple[str, bool]:
        return 'Copy', True

    monkeypatch.setattr(QInputDialog, 'getText', name)

    tab._config_action('dup')  # pyright: ignore[reportPrivateUsage]

    assert len(warnings) == 1
    assert 'Copy' not in config.profiles.names()


#
# Dragging
#


@pytest.mark.parametrize(
    ('dragged', 'target', 'edge', 'expected'),
    [
        ((2,), (0,), 'top', ['c', 'a', 'b', ['x', 'y']]),
        ((0,), (2,), 'bottom', ['b', 'c', 'a', ['x', 'y']]),
        ((0,), (3, 1), 'top', ['b', 'c', ['x', 'a', 'y']]),
        ((0,), (3,), 'middle', ['b', 'c', ['x', 'y', 'a']]),
    ],
    ids=['above', 'below', 'above inside a group', 'into a group'],
)
def test_a_row_can_be_dropped_beside_another(
    config: AppConfig,
    tab: ReplacerTab,
    dragged: tuple[int, ...],
    target: tuple[int, ...],
    edge: str,
    expected: list[object],
) -> None:
    group: JsonObject = {
        'type': 'group',
        'name': 'group',
        'expanded': True,
        'children': [_profile('x', 1), _profile('y', 1)],
    }
    rules: list[JsonValue] = [_profile('a', 1), _profile('b', 1), _profile('c', 1), group]
    config.profiles.set_rules(config.profiles.shown, rules)
    tab._refresh_tree()  # pyright: ignore[reportPrivateUsage]
    QApplication.processEvents()
    _select(tab, dragged)
    tree = tab.tree
    item = tab._item_for_path(target)  # pyright: ignore[reportPrivateUsage]
    assert item is not None
    rect = tree.visualItemRect(item)
    y = {'top': rect.top() + 1, 'bottom': rect.bottom() - 1, 'middle': rect.center().y()}[edge]

    # Real drag events, as Qt sends them
    point = QPoint(rect.left() + 20, y)
    mime = tree.model().mimeData(tree.selectionModel().selectedIndexes())
    action, buttons = Qt.DropAction.MoveAction, Qt.MouseButton.LeftButton
    modifiers = Qt.KeyboardModifier.NoModifier
    with pytest.warns(DeprecationWarning):
        enter = QDragEnterEvent(point, action, mime, buttons, modifiers)
        move = QDragMoveEvent(point, action, mime, buttons, modifiers)
    drop = QDropEvent(QPointF(point), action, mime, buttons, modifiers)
    for event in (enter, move, drop):
        QApplication.sendEvent(tree.viewport(), event)

    assert drop.isAccepted()
    assert _shape(config.profiles.rules(config.profiles.shown)) == expected


