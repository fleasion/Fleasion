"""Memory-first custom FastFlags with bounded, debounced persistence."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest

from fleasion.config.settings import CUSTOM_FFLAG_FIELDS
from fleasion.config import app_config as config_module
from fleasion.config import settings_file
from fleasion.proxy.addons.custom_fflags import CustomFFlagModifier

if TYPE_CHECKING:
    from pathlib import Path


def _new_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> config_module.AppConfig:
    root = tmp_path / 'Fleasion'
    monkeypatch.setattr(config_module, 'CONFIG_FILE', root / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', root / 'configs')
    return config_module.load_app_config()


def test_fastflag_changes_use_memory_without_persisting_until_debounce(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _new_config(tmp_path, monkeypatch)
    path = tmp_path / 'Fleasion' / 'settings.json'
    config.file.flush()
    disk_before = path.read_bytes()
    events: list[dict[str, str]] = []
    _subscription = config.settings.follow(
        None, *CUSTOM_FFLAG_FIELDS, slot=lambda: events.append(config.settings.custom_fflags)
    )
    modifier = CustomFFlagModifier(config.settings, settings_file=config.file)
    config.settings.custom_fflags_enabled = True
    config.settings.custom_fflags = {'FFlagImmediate': '1'}
    assert config.file.has_pending_save
    assert events == [{}, {'FFlagImmediate': '1'}]
    assert path.read_bytes() == disk_before

    # In-memory requests cannot require reading an outdated file
    original = path.read_text

    def forbidden_read(*_args: object, **_kwargs: object) -> str:
        msg = 'No settings disk read permitted during FastFlag delivery'
        raise AssertionError(msg)

    monkeypatch.setattr(path.__class__, 'read_text', lambda self, *args, **kwargs: (
        forbidden_read(*args, **kwargs) if self == path else original(*args, **kwargs)
    ))
    assert modifier.runtime_flags()['FFlagImmediate'] == '1'
    assert modifier.is_enabled()
    monkeypatch.undo()

    config.file.flush()
    updated = json.loads(path.read_text())
    assert updated['custom_fflags_enabled'] is True
    assert updated['custom_fflags'] == {'FFlagImmediate': '1'}
    assert not config.file.has_pending_save


def test_500ms_trailing_debounce_only_persists_the_final_fastflag_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _new_config(tmp_path, monkeypatch)
    path = tmp_path / 'Fleasion' / 'settings.json'
    config.file.flush()
    original = path.read_bytes()
    assert settings_file.SAVE_DELAY_SECONDS == 0.5
    monkeypatch.setattr(settings_file, 'SAVE_DELAY_SECONDS', 0.08)

    config.settings.custom_fflags_enabled = True
    config.settings.custom_fflags = {'FFlagA': 'A'}
    time.sleep(0.045)
    config.settings.custom_fflags = {'FFlagA': 'B'}
    assert path.read_bytes() == original
    time.sleep(0.05)
    assert path.read_bytes() == original
    time.sleep(0.09)
    saved = json.loads(path.read_text())
    assert saved['custom_fflags_enabled'] is True
    assert saved['custom_fflags'] == {'FFlagA': 'B'}
    assert not config.file.has_pending_save


def test_an_explicit_save_includes_pending_flags_and_stops_the_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _new_config(tmp_path, monkeypatch)
    path = tmp_path / 'Fleasion' / 'settings.json'
    config.file.flush()
    monkeypatch.setattr(settings_file, 'SAVE_DELAY_SECONDS', 0.04)
    config.settings.custom_fflags_enabled = True
    config.settings.custom_fflags = {'FFlagB': 'Saved'}
    config.state.time_wasted_seconds += 3
    config.file.flush()
    written = path.read_bytes()
    saved = json.loads(written)
    assert not config.file.has_pending_save
    assert saved['custom_fflags'] == {'FFlagB': 'Saved'}
    assert saved['time_wasted_seconds'] == config.state.time_wasted_seconds
    time.sleep(0.07)
    assert path.read_bytes() == written


def test_flush_persists_all_enabled_and_folder_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _new_config(tmp_path, monkeypatch)
    config.settings.custom_fflags_enabled = True
    config.settings.custom_fflags = {'FFlagA': 'True'}
    config.settings.custom_fflag_disabled = ['FFlagA']
    config.settings.custom_fflag_folders = {'MyFolder': ['FFlagA']}
    config.settings.custom_fflag_disabled_folders = ['MyFolder']
    config.file.flush()
    reloaded = config_module.load_app_config()
    assert reloaded.settings.custom_fflags_enabled
    assert reloaded.settings.custom_fflags == {'FFlagA': 'True'}
    assert reloaded.settings.custom_fflag_disabled == ['FFlagA']
    assert reloaded.settings.custom_fflag_folders == {'MyFolder': ['FFlagA']}
    assert reloaded.settings.custom_fflag_disabled_folders == ['MyFolder']


def test_external_disk_edit_is_still_detected_at_explicit_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _new_config(tmp_path, monkeypatch)
    path = tmp_path / 'Fleasion' / 'settings.json'
    config.settings.custom_fflags_enabled = True
    config.settings.custom_fflags = {'FFlagA': 'FromGUI'}
    config.file.flush()
    modifier = CustomFFlagModifier(config.settings, settings_file=config.file)
    assert modifier.runtime_flags()['FFlagA'] == 'FromGUI'

    modified = json.loads(path.read_text())
    modified['custom_fflags'] = {'FFlagA': 'FromExternalEditor'}
    path.write_text(json.dumps(modified))
    assert modifier.runtime_flags()['FFlagA'] == 'FromGUI'
    modifier.check_external_settings_changes()
    assert modifier.runtime_flags()['FFlagA'] == 'FromExternalEditor'

    # GUI changes immediately take precedence even before the next disk write
    config.settings.custom_fflags = {'FFlagA': 'FromGUIAgain'}
    assert config.file.has_pending_save
    assert modifier.runtime_flags()['FFlagA'] == 'FromGUIAgain'
    modifier.check_external_settings_changes()
    assert modifier.runtime_flags()['FFlagA'] == 'FromGUIAgain'
    config.file.flush()
    assert json.loads(path.read_text())['custom_fflags']['FFlagA'] == 'FromGUIAgain'


def test_windows_cache_uses_live_flags_after_an_external_settings_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _new_config(tmp_path, monkeypatch)
    settings_path = tmp_path / 'Fleasion' / 'settings.json'
    config.settings.custom_fflags_enabled = True
    config.settings.custom_fflags = {'FFlagOld': '1'}
    config.file.flush()
    cache_path = tmp_path / 'flag_cache.dat'
    cache_path.write_bytes(
        b'\x00\x00\x00\x00\x00'
        + json.dumps({'applicationSettings': {'FFlagNew': 'Old', 'Existing': 'Yes'}}).encode()
    )
    modifier = CustomFFlagModifier(
        config.settings, cache_path, settings_file=config.file
    )

    # An out-of-process change is read only at the explicit cache boundary
    external = json.loads(settings_path.read_text())
    external['custom_fflags'] = {'FFlagExternal': '1'}
    settings_path.write_text(json.dumps(external))
    modifier.check_external_settings_changes()
    assert modifier.runtime_flags()['FFlagExternal'] == '1'

    # A subsequent GUI edit supersedes that snapshot immediately; the Windows
    # startup cache must remove disabled names from the current GUI config
    config.settings.custom_fflags = {'FFlagNew': '1'}
    config.settings.custom_fflag_disabled = ['FFlagNew']
    assert modifier.runtime_flags().get('FFlagExternal') is None
    assert 'FFlagNew' not in modifier.runtime_flags()
    assert modifier.prime_windows_flag_cache()
    result = json.loads(cache_path.read_bytes()[5:])['applicationSettings']
    assert result['Existing'] == 'Yes'
    assert 'FFlagNew' not in result
    config.file.flush()


def test_invalid_external_settings_do_not_preserve_stale_external_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _new_config(tmp_path, monkeypatch)
    settings_path = tmp_path / 'Fleasion' / 'settings.json'
    config.settings.custom_fflags_enabled = True
    config.settings.custom_fflags = {'FFlagA': 'GUI'}
    config.file.flush()
    modifier = CustomFFlagModifier(config.settings, settings_file=config.file)
    external = json.loads(settings_path.read_text())
    external['custom_fflags'] = {'FFlagA': 'External'}
    settings_path.write_text(json.dumps(external))
    modifier.check_external_settings_changes()
    assert modifier.runtime_flags()['FFlagA'] == 'External'

    # A temporarily incomplete settings file is not a valid external snapshot
    settings_path.write_text('[]')
    modifier.check_external_settings_changes()
    assert modifier.runtime_flags()['FFlagA'] == 'GUI'
