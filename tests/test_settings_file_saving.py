from __future__ import annotations

import json
import os
import threading
import time
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.config import settings_file as settings_file_module
from fleasion.config.migrations import SETTINGS_VERSION, VERSION_KEY
from fleasion.config.settings_file import SettingsFile

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.utils.formats.json_types import JsonValue


def _saved(path: Path, **values: object) -> Path:
    path.write_text(json.dumps({VERSION_KEY: SETTINGS_VERSION, **values}), encoding='utf-8')
    return path


def _wait_for(condition: object, timeout: float = 3.0) -> None:
    # Saves handed to the GUI thread arrive through its event loop
    app = QApplication.instance() or QApplication([])
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if callable(condition) and condition():
            return
        time.sleep(0.02)
    pytest.fail('timed out waiting for the settings file')


@pytest.fixture
def quick_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_file_module, 'SAVE_DELAY_SECONDS', 0.05)
    monkeypatch.setattr(settings_file_module, 'RETRY_DELAY_SECONDS', 0.05)


@pytest.mark.usefixtures('quick_saves')
def test_a_setting_changed_on_a_worker_thread_is_saved(tmp_path: Path) -> None:
    path = _saved(tmp_path / 'settings.json', always_on_top=False)
    file = SettingsFile(path)

    worker = threading.Thread(target=lambda: setattr(file.settings, 'always_on_top', True))
    worker.start()
    worker.join()

    _wait_for(lambda: json.loads(path.read_text()).get('always_on_top') is True)
    assert not file.has_pending_save


@pytest.mark.usefixtures('quick_saves')
def test_the_save_thread_never_merges_edits_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _saved(tmp_path / 'settings.json')
    file = SettingsFile(path)
    merged_on: list[str] = []
    real_merge = SettingsFile._merge_edits_made_elsewhere  # pyright: ignore[reportPrivateUsage]

    def recording_merge(self: SettingsFile) -> None:
        merged_on.append(threading.current_thread().name)
        real_merge(self)

    # Another program writes the file just after the save thread first looks
    answers = iter([False])

    def edited_elsewhere(_self: SettingsFile) -> bool:
        return next(answers, True)

    monkeypatch.setattr(SettingsFile, '_edited_elsewhere', edited_elsewhere)
    monkeypatch.setattr(SettingsFile, '_merge_edits_made_elsewhere', recording_merge)
    file.settings.close_to_tray = False

    _wait_for(lambda: not file.has_pending_save)
    assert [name for name in merged_on if name != threading.main_thread().name] == []


@pytest.mark.usefixtures('quick_saves')
def test_a_failed_background_save_stays_pending_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _saved(tmp_path / 'settings.json')
    file = SettingsFile(path)
    real_write = settings_file_module.write_json
    failures = [OSError('locked by another program')]

    def write_once_failing(target: Path, data: JsonValue) -> None:
        # Files other tests left behind may still save meanwhile
        if target == path and failures:
            raise failures.pop()
        real_write(target, data)

    monkeypatch.setattr(settings_file_module, 'write_json', write_once_failing)
    file.settings.close_to_tray = False

    _wait_for(lambda: not failures)
    assert file.has_pending_save
    _wait_for(lambda: not file.has_pending_save)
    assert json.loads(path.read_text())['close_to_tray'] is False


@pytest.mark.usefixtures('quick_saves')
def test_a_flush_writes_once_and_cancels_the_pending_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _saved(tmp_path / 'settings.json')
    file = SettingsFile(path)
    writes: list[JsonValue] = []
    real_write = settings_file_module.write_json

    def counting_write(target: Path, data: JsonValue) -> None:
        # Files other tests left behind may still save meanwhile
        if target == path:
            writes.append(data)
        real_write(target, data)

    monkeypatch.setattr(settings_file_module, 'write_json', counting_write)
    file.settings.custom_fflags = {'FFlagExample': 'True'}
    file.state.custom_fflags_warning_accepted = True
    file.flush()
    time.sleep(0.2)
    _wait_for(lambda: True)

    assert len(writes) == 1
    saved = json.loads(path.read_text())
    assert saved['custom_fflags'] == {'FFlagExample': 'True'}
    assert saved['custom_fflags_warning_accepted'] is True


@pytest.mark.usefixtures('quick_saves')
def test_a_save_keeps_settings_another_program_changed_meanwhile(tmp_path: Path) -> None:
    path = _saved(tmp_path / 'settings.json', close_to_tray=True, custom_fflags={'A': '1'})
    file = SettingsFile(path)
    file.settings.close_to_tray = False

    # A script edits the file before the delayed save runs
    edited = json.loads(path.read_text())
    edited['custom_fflags'] = {'A': '2'}
    edited['close_to_tray'] = True
    edited['setting_from_a_newer_build'] = 'kept'
    path.write_text(json.dumps(edited))

    _wait_for(lambda: not file.has_pending_save)
    saved = json.loads(path.read_text())
    assert saved['custom_fflags'] == {'A': '2'}
    assert file.settings.custom_fflags == {'A': '2'}
    # Fleasion's own change to the same file wins for the setting it changed
    assert saved['close_to_tray'] is False
    assert saved['setting_from_a_newer_build'] == 'kept'


def test_a_deleted_file_never_resets_settings_on_save(tmp_path: Path) -> None:
    path = _saved(tmp_path / 'settings.json', audio_volume=30)
    file = SettingsFile(path)
    path.unlink()
    file.settings.close_to_tray = False
    file.flush()

    saved = json.loads(path.read_text())
    assert saved['audio_volume'] == 30
    assert saved['close_to_tray'] is False


def test_records_keep_values_a_newer_build_added(tmp_path: Path) -> None:
    path = _saved(
        tmp_path / 'settings.json',
        username_spoofer={'self_name': 'me', 'newer_choice': 7},
        profile_picture_entries=[{'enabled': True, 'newer_field': 'x'}],
    )
    file = SettingsFile(path)
    file.settings.close_to_tray = False
    file.flush()

    saved = json.loads(path.read_text())
    assert saved['username_spoofer']['newer_choice'] == 7
    assert saved['profile_picture_entries'][0]['newer_field'] == 'x'


def test_reading_settings_for_a_repair_never_rewrites_the_file(tmp_path: Path) -> None:
    path = tmp_path / 'settings.json'
    legacy = json.dumps({'language': 'fr', 'rosemary_app_path': 'Caf\u00e9'}).encode('cp1252')
    path.write_bytes(legacy.replace(b'\\u00e9', '\u00e9'.encode('cp1252')))
    before = path.read_bytes()

    assert SettingsFile.read_preferences(path).language == 'fr'
    assert path.read_bytes() == before
