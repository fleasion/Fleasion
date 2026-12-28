# pyright: reportPrivateUsage=false
"""Rows, previews and preset controls of the Modifications tab over a real manager."""

from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import requests
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from fleasion.gui import modifications_tab
from fleasion.gui.modifications_tab import ModificationsTab, ModPreviewDialog, ModRowWidget
from fleasion.gui.unreadable_files import UnreadableFileNotice
from fleasion.modifications import manager as modifications_manager
from fleasion.modifications.global_settings_manager import GlobalSettingsManager
from fleasion.modifications.manager import ModificationManager

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fleasion.app.roblox_monitor import RobloxExitMonitor

    type ManagerFactory = Callable[..., ModificationManager]
    type TabFactory = Callable[..., ModificationsTab]

_BUILTIN_OOF = r'content\sounds\oof.ogg'
_TYPED_OOF = 'content/sounds/oof.ogg'
_FLAGS_REL = Path('ClientSettings') / 'ClientAppSettings.json'
_WAIT_SECONDS = 5.0


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    return cast('QApplication', instance) if instance is not None else QApplication([])


@pytest.fixture
def install(tmp_path: Path) -> Path:
    folder = tmp_path / 'install'
    folder.mkdir()
    return folder


@pytest.fixture
def make_manager(
    tmp_path: Path, install: Path, monkeypatch: pytest.MonkeyPatch, app: QApplication
) -> ManagerFactory:
    """Build real managers over one temporary install, saved data and originals."""
    del app
    config = tmp_path / 'config'
    config.mkdir()
    monkeypatch.setattr(modifications_manager, 'MODIFICATIONS_JSON', config / 'modifications.json')
    monkeypatch.setattr(modifications_manager, 'MOD_ORIGINALS_DIR', config / 'ModOriginals')
    monkeypatch.setattr(modifications_tab, 'MOD_ORIGINALS_DIR', config / 'ModOriginals')
    monkeypatch.setattr(modifications_manager, 'MOD_CACHE_DIR', config / 'ModCache')
    monkeypatch.setattr(modifications_manager, 'READ_ONLY_STATE_FILE', config / 'modes.json')
    monkeypatch.setattr(modifications_manager, '_find_roblox_dirs', lambda: [install])
    no_dirs: list[Path] = []
    monkeypatch.setattr(
        GlobalSettingsManager, '_find_all_user_roblox_dirs', staticmethod(lambda: no_dirs)
    )

    def build(**data: object) -> ModificationManager:
        saved: dict[str, object] = {'entries': [], 'fast_flags': {}, 'global_settings': {}, **data}
        (config / 'modifications.json').write_text(json.dumps(saved), encoding='utf-8')
        return ModificationManager()

    return build


@pytest.fixture
def make_tab(app: QApplication) -> Iterator[TabFactory]:
    tabs: list[ModificationsTab] = []

    def build(
        manager: ModificationManager, monitor: RobloxExitMonitor | None = None
    ) -> ModificationsTab:
        tab = ModificationsTab(manager, monitor)
        tabs.append(tab)
        return tab

    yield build
    for tab in tabs:
        tab.close()
        tab.deleteLater()
    app.processEvents()


def _entry(source: Path, target: str, **extra: object) -> dict[str, object]:
    return {
        'id': target,
        'display_name': 'My sound',
        'target_path': target,
        'source_type': 'local_file',
        'source_value': str(source),
        'status': 'applied',
        **extra,
    }


def _wait_until(app: QApplication, condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return False


def _saved(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / 'config' / 'modifications.json').read_text(encoding='utf-8'))


#
# Row status
#


def test_a_failed_restore_stays_an_error_that_can_be_reset(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch, app: QApplication
) -> None:
    source = tmp_path / 'new.ogg'
    source.write_bytes(b'new')
    manager = make_manager(entries=[_entry(source, _BUILTIN_OOF)])
    row = ModRowWidget(manager, 'Oof', _BUILTIN_OOF)

    def refuse(_target: str) -> bool:
        msg = 'in use'
        raise PermissionError(msg)

    monkeypatch.setattr(manager, '_restore_target_locked', refuse)
    row._pending_timer.setInterval(1)
    row.apply_raw_source(str(source))

    assert not row._pending_timer.isActive()
    app.processEvents()
    assert 'in use' in row._source_edit.toolTip()
    assert not row._reset_btn.isHidden()


def test_the_sky_faces_button_keeps_the_error_of_a_failed_restore(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / 'new.png'
    source.write_bytes(b'new')
    manager = make_manager(entries=[_entry(source, _BUILTIN_OOF)])
    row = ModRowWidget(manager, 'Oof', _BUILTIN_OOF)

    def refuse(_target: str) -> bool:
        msg = 'in use'
        raise PermissionError(msg)

    monkeypatch.setattr(manager, '_restore_target_locked', refuse)
    row.apply_source_external('local_file', str(source))

    assert 'in use' in row._source_edit.toolTip()


def test_resetting_an_untracked_change_reports_a_failed_restore(
    make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = make_manager()
    row = ModRowWidget(manager, 'Oof', _BUILTIN_OOF)
    row._update_status('orphaned_stash')

    def refuse(_target: str) -> bool:
        msg = 'in use'
        raise PermissionError(msg)

    monkeypatch.setattr(manager, '_restore_target_locked', refuse)
    row._on_reset()

    assert 'in use' in row._source_edit.toolTip()
    assert not row._reset_btn.isHidden()


#
# One row per file
#


def _fill_custom_dialog(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> tuple[list[str], list[int]]:
    """Answer the next custom modification dialog, and record its warnings and result."""
    warnings: list[str] = []
    results: list[int] = []

    def warn(_parent: object, _title: str, text: str) -> None:
        warnings.append(text)

    def answer(dialog: modifications_tab._CustomModDialog) -> int:
        dialog._name_edit.setText('My sound')
        dialog._target_edit.setText(target)
        dialog._on_accept()
        results.append(dialog.result())
        return dialog.result()

    monkeypatch.setattr(QMessageBox, 'warning', warn)
    monkeypatch.setattr(modifications_tab._CustomModDialog, 'exec', answer)
    return warnings, results


@pytest.mark.parametrize('target', [_TYPED_OOF, _BUILTIN_OOF, './Content/Sounds/OOF.ogg'])
def test_a_custom_mod_cannot_take_a_file_that_has_a_row(
    make_manager: ManagerFactory,
    make_tab: TabFactory,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    tab = make_tab(make_manager())
    warnings, results = _fill_custom_dialog(monkeypatch, target)

    tab._on_add_custom()

    assert results == [QDialog.DialogCode.Rejected]
    assert not tab._custom_rows
    assert len(warnings) == 1
    assert tab._row_widgets[_BUILTIN_OOF].display_name in warnings[0]


def test_a_custom_mod_for_another_file_is_added(
    make_manager: ManagerFactory, make_tab: TabFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = make_tab(make_manager())
    warnings, _results = _fill_custom_dialog(monkeypatch, 'content/sounds/other.ogg')

    tab._on_add_custom()

    assert [row.target_path for row in tab._custom_rows] == ['content/sounds/other.ogg']
    assert warnings == []


def test_a_saved_custom_mod_of_a_builtin_file_is_shown_in_the_builtin_row(
    tmp_path: Path, make_manager: ManagerFactory, make_tab: TabFactory
) -> None:
    source = tmp_path / 'new.ogg'
    source.write_bytes(b'new')
    tab = make_tab(make_manager(entries=[_entry(source, _TYPED_OOF)]))

    row = tab._row_widgets[_BUILTIN_OOF]
    assert row._entry_id == _TYPED_OOF
    assert row._source_edit.text() == str(source)
    assert not tab._custom_rows


def test_two_saved_mods_of_one_file_both_stay_removable(
    tmp_path: Path, make_manager: ManagerFactory, make_tab: TabFactory
) -> None:
    source = tmp_path / 'new.ogg'
    source.write_bytes(b'new')
    entries = [_entry(source, _TYPED_OOF), _entry(source, _BUILTIN_OOF)]
    tab = make_tab(make_manager(entries=entries))

    assert tab._row_widgets[_BUILTIN_OOF]._entry_id == _BUILTIN_OOF
    assert [row._entry_id for row in tab._custom_rows] == [_TYPED_OOF]


#
# Dialogs
#


def test_the_sky_faces_dialog_shows_a_readable_file_filter(
    make_manager: ManagerFactory, make_tab: TabFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = make_tab(make_manager())
    filters: list[str] = []

    def cancel(_parent: object, _title: str, _folder: str, file_filter: str) -> tuple[str, str]:
        filters.append(file_filter)
        return '', ''

    def no_asset_id(*_args: object) -> tuple[str, bool]:
        return '', False

    monkeypatch.setattr(QFileDialog, 'getOpenFileName', cancel)
    monkeypatch.setattr(QInputDialog, 'getText', no_asset_id)
    tab._on_apply_all_sky()

    assert len(filters) == 1
    assert '*.png' in filters[0]


def test_a_new_head_variant_has_the_name_it_gets_after_a_restart(
    make_manager: ManagerFactory, make_tab: TabFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = make_tab(make_manager())

    def pick(*_args: object) -> tuple[str, bool]:
        return 'headA.mesh', True

    monkeypatch.setattr(QInputDialog, 'getItem', pick)
    tab._on_add_head_variant()

    assert tab._row_widgets[r'content\avatar\heads\headA.mesh']._name_label.text() == 'Head A'


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_the_export_location_opens_as_a_folder_without_explorer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    exported = tmp_path / 'oof.ogg'
    exported.write_bytes(b'data')
    opened: list[Path] = []

    def popen(command: list[str], **_kwargs: object) -> None:
        msg = f'started {command[0]}'
        raise AssertionError(msg)

    monkeypatch.setattr(modifications_tab.subprocess, 'Popen', popen)
    monkeypatch.setattr(modifications_tab, 'open_folder', opened.append)
    monkeypatch.setattr(sys, 'platform', platform)
    ModPreviewDialog._open_export_location([exported])

    assert opened == [tmp_path]


def test_the_export_location_is_selected_in_explorer_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exported = tmp_path / 'oof.ogg'
    exported.write_bytes(b'data')
    commands: list[list[str]] = []

    def popen(command: list[str], **_kwargs: object) -> None:
        commands.append(command)

    monkeypatch.setattr(modifications_tab.subprocess, 'Popen', popen)
    monkeypatch.setattr(sys, 'platform', 'win32')
    ModPreviewDialog._open_export_location([exported])

    assert [command[1:] for command in commands] == [['/select,', str(exported)]]
    assert commands[0][0].endswith('explorer.exe')


#
# Previews
#


def _refuse_reads_of(monkeypatch: pytest.MonkeyPatch, refused: Path) -> None:
    read_bytes = Path.read_bytes

    def fake(path: Path) -> bytes:
        if path == refused:
            msg = 'no access'
            raise PermissionError(msg)
        return read_bytes(path)

    monkeypatch.setattr(Path, 'read_bytes', fake)


def test_a_preview_opens_and_says_so_when_the_file_cannot_be_read(
    install: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = install / 'content' / 'sounds' / 'oof.ogg'
    file.parent.mkdir(parents=True)
    file.write_bytes(b'data')
    _refuse_reads_of(monkeypatch, file)

    dialog = ModPreviewDialog(make_manager(), _BUILTIN_OOF, 'Oof')

    texts = [label.text() for label in dialog.findChildren(QLabel)]
    assert sum('no access' in text for text in texts) == 2
    dialog.deleteLater()


@pytest.mark.parametrize('converted', [False, True])
def test_a_failed_preview_export_is_reported(
    tmp_path: Path,
    install: Path,
    make_manager: ManagerFactory,
    monkeypatch: pytest.MonkeyPatch,
    converted: bool,
) -> None:
    file = install / 'content' / 'data.bin'
    file.parent.mkdir(parents=True)
    file.write_bytes(b'data')
    dialog = ModPreviewDialog(make_manager(), r'content\data.bin', 'Data')
    dialog._mod_converted_bytes = b'converted'
    warnings: list[str] = []

    def warn(_parent: object, _title: str, text: str) -> None:
        warnings.append(text)

    def save_as(*_args: object) -> tuple[str, str]:
        return str(tmp_path / 'missing folder' / 'out.bin'), ''

    monkeypatch.setattr(QMessageBox, 'warning', warn)
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', save_as)
    if converted:
        dialog._on_export_converted()
    else:
        dialog._on_export()

    assert len(warnings) == 1
    assert 'missing folder' in warnings[0]
    dialog.deleteLater()


#
# FastFlag presets
#


def test_reset_all_turns_the_presets_off_in_the_tab_too(
    install: Path, tmp_path: Path, make_manager: ManagerFactory, make_tab: TabFactory
) -> None:
    manager = make_manager(fast_flags_enabled=True, fast_flags={'grey_sky': True})
    manager.reapply_all()
    assert (install / _FLAGS_REL).is_file()
    tab = make_tab(manager)
    assert tab._fflag_toggle.isChecked()

    tab._fflag_widget._on_reset_all()

    assert not tab._fflag_toggle.isChecked()
    assert not tab._fflag_widget._preset_container.isEnabled()
    assert not manager.fast_flags_enabled
    assert _saved(tmp_path)['fast_flags_enabled'] is False
    assert not (install / _FLAGS_REL).exists()


class _RunningPlayer(QObject):
    player_status_changed = Signal(bool)

    def is_player_running(self) -> bool:
        return True


def _expand(app: QApplication, section: QWidget) -> None:
    """Show the content of a collapsed section."""
    content = section.parentWidget()
    assert content is not None
    content.setVisible(True)
    app.processEvents()
    assert section.isVisible()


def _cap(tmp_path: Path) -> object:
    return cast('dict[str, object]', _saved(tmp_path)['global_settings']).get('framerate_cap')


def test_an_edit_made_just_before_closing_is_kept(
    install: Path,
    tmp_path: Path,
    make_manager: ManagerFactory,
    make_tab: TabFactory,
    app: QApplication,
) -> None:
    manager = make_manager(fast_flags_enabled=True)
    tab = make_tab(manager)
    tab.show()
    section = tab._fflag_widget
    _expand(app, section)

    section._grey_sky.setChecked(True)
    section._framerate_cap.setValue(144)
    tab.close()

    assert cast('dict[str, object]', _saved(tmp_path)['fast_flags'])['grey_sky'] is True
    assert _cap(tmp_path) == 144
    assert not section._debounce_timer.isActive()
    assert not section._framerate_debounce_timer.isActive()

    # Fleasion may stay open in the tray, so the flags must be on disk too, and
    # exiting restores the files after this
    assert (install / _FLAGS_REL).is_file()
    manager.restore_all()
    assert not (install / _FLAGS_REL).exists()


def test_an_edit_made_just_before_closing_waits_for_roblox(
    install: Path,
    tmp_path: Path,
    make_manager: ManagerFactory,
    make_tab: TabFactory,
    app: QApplication,
) -> None:
    manager = make_manager(fast_flags_enabled=True)
    monitor = _RunningPlayer()
    tab = make_tab(manager, cast('RobloxExitMonitor', monitor))
    tab.show()
    section = tab._fflag_widget
    _expand(app, section)

    section._grey_sky.setChecked(True)
    tab.close()

    assert cast('dict[str, object]', _saved(tmp_path)['fast_flags'])['grey_sky'] is True
    assert not (install / _FLAGS_REL).exists()
    assert manager.pending_modifications_queue.has_pending()


#
# Usernames of profile pictures
#


def _pfp_tab(target: str) -> ModificationsTab:
    tab = ModificationsTab(cast('ModificationManager', object()), defer_setup=True)
    tab._pfp_loading = False
    tab._PFP_RETRY_DELAY_SECONDS = 0.02
    tab._pfp_table = QTableWidget(1, 4, tab)
    tab._pfp_table.setItem(0, tab._PFP_COL_TARGET, QTableWidgetItem(target))
    tab._pfp_table.setItem(0, tab._PFP_COL_USERNAME, QTableWidgetItem(''))
    return tab


def _answer_lookups(
    monkeypatch: pytest.MonkeyPatch, *answers: int | Exception
) -> list[str]:
    """Answer username lookups in order, repeating the last answer."""
    calls: list[str] = []

    def get(url: str, **_kwargs: object) -> requests.Response:
        answer = answers[min(len(calls), len(answers) - 1)]
        calls.append(url)
        if isinstance(answer, Exception):
            raise answer
        response = requests.Response()
        response.status_code = answer
        response.raw = io.BytesIO(b'{"name": "Alice"}')
        return response

    monkeypatch.setattr(requests, 'get', get)
    return calls


@pytest.mark.parametrize('failure', [requests.ConnectionError('offline'), 429, 503])
def test_a_username_lookup_that_failed_is_tried_again(
    app: QApplication, monkeypatch: pytest.MonkeyPatch, failure: int | Exception
) -> None:
    calls = _answer_lookups(monkeypatch, failure, 200)
    tab = _pfp_tab('123')
    username = tab._pfp_table.item(0, tab._PFP_COL_USERNAME)
    assert username is not None

    tab._request_pfp_username(0, '123')
    assert _wait_until(app, lambda: username.text() == 'Alice')
    assert len(calls) == 2
    tab.close()
    tab.deleteLater()


def test_a_username_that_does_not_exist_is_looked_up_once(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _answer_lookups(monkeypatch, 404)
    tab = _pfp_tab('123')
    username = tab._pfp_table.item(0, tab._PFP_COL_USERNAME)
    assert username is not None

    tab._request_pfp_username(0, '123')
    assert _wait_until(app, lambda: username.text() == '(not found)')
    tab._request_pfp_username(0, '123')
    assert username.text() == '(not found)'
    assert len(calls) == 1
    tab.close()
    tab.deleteLater()


#
# Saved modifications that can't be read
#


def test_unreadable_modifications_are_explained_once(
    tmp_path: Path,
    make_manager: ManagerFactory,
    make_tab: TabFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = tmp_path / 'config' / 'modifications.json'
    monkeypatch.setattr(modifications_tab, 'MODIFICATIONS_JSON', saved)

    def notices(manager: ModificationManager) -> list[str]:
        tab = make_tab(manager)
        tab.show()
        labels = tab.findChildren(UnreadableFileNotice)
        return [label.text() for label in labels if label.isVisible()]

    assert notices(make_manager()) == []

    saved.write_text('{"entries": [', encoding='utf-8')
    manager = ModificationManager()
    (notice,) = notices(manager)
    assert 'modifications.json.unreadable-' in notice
    assert str(saved.parent) in notice
    assert notices(manager) == []
