"""Versioned settings migrations run once, in order, and only on older files."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from fleasion.appearance import DEFAULT_ACCENT, DEFAULT_COLOR_MODE
from fleasion.config import app_config as app_config_module, migrations
from fleasion.config.migrations import SETTINGS_VERSION, VERSION_KEY

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.utils.formats.json_types import JsonObject


@pytest.fixture
def settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(app_config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(app_config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return tmp_path / 'settings.json'


def _saved(path: Path) -> JsonObject:
    return json.loads(path.read_text(encoding='utf-8'))


def test_unversioned_settings_rerun_onboarding_once(settings_file: Path) -> None:
    settings_file.write_text(
        json.dumps({'first_time_setup_complete': True, 'language': 'de'}), encoding='utf-8'
    )

    config = app_config_module.AppConfig.load()
    assert not config.state.first_time_setup_complete
    assert config.settings.language == 'de'

    # The upgrade is saved straight away, so it survives an exit from setup
    assert _saved(settings_file)[VERSION_KEY] == SETTINGS_VERSION
    assert _saved(settings_file)['first_time_setup_complete'] is False

    config.state.first_time_setup_complete = True
    config.file.flush()
    assert app_config_module.AppConfig.load().state.first_time_setup_complete


def test_current_settings_are_left_alone(settings_file: Path) -> None:
    current = {VERSION_KEY: SETTINGS_VERSION, 'first_time_setup_complete': True}
    settings_file.write_text(json.dumps(current), encoding='utf-8')
    before = settings_file.stat().st_mtime_ns

    assert app_config_module.AppConfig.load().state.first_time_setup_complete
    assert settings_file.stat().st_mtime_ns == before


def test_settings_from_a_newer_build_keep_their_version(settings_file: Path) -> None:
    newer = {VERSION_KEY: SETTINGS_VERSION + 5, 'first_time_setup_complete': True}
    settings_file.write_text(json.dumps(newer), encoding='utf-8')

    config = app_config_module.AppConfig.load()
    assert config.state.first_time_setup_complete
    assert config.file.stored()[VERSION_KEY] == SETTINGS_VERSION + 5


def test_new_installs_start_at_the_current_version(settings_file: Path) -> None:
    config = app_config_module.AppConfig.load()
    assert config.file.stored()[VERSION_KEY] == SETTINGS_VERSION
    assert not settings_file.exists()


def test_migrations_run_in_order_from_the_stored_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []

    def step(name: str) -> migrations.Migration:
        def run(settings: JsonObject) -> None:
            ran.append(name)
            settings[name] = True

        return run

    monkeypatch.setattr(migrations, 'MIGRATIONS', (step('one'), step('two'), step('three')))
    monkeypatch.setattr(migrations, 'SETTINGS_VERSION', 3)

    settings: JsonObject = {VERSION_KEY: 1}
    assert migrations.migrate(settings)
    assert ran == ['two', 'three']
    assert settings == {VERSION_KEY: 3, 'two': True, 'three': True}

    ran.clear()
    assert not migrations.migrate(settings)
    assert ran == []


@pytest.mark.parametrize('version', [None, 'two', -4, True])
def test_unreadable_versions_run_every_migration(version: object) -> None:
    settings: JsonObject = {'first_time_setup_complete': True}
    if version is not None:
        settings[VERSION_KEY] = version  # pyright: ignore[reportArgumentType]
    assert migrations.migrate(settings)
    assert settings[VERSION_KEY] == SETTINGS_VERSION
    assert settings['first_time_setup_complete'] is False


def test_the_active_config_becomes_the_enabled_list() -> None:
    settings: JsonObject = {'active_config': 'PvP'}
    assert migrations.migrate(settings)
    assert settings['enabled_configs'] == ['PvP']
    assert settings['last_config'] == 'PvP'
    assert 'active_config' not in settings


def test_migration_names_match_their_version() -> None:
    for version, migration in enumerate(migrations.MIGRATIONS, start=1):
        assert migration.__name__.startswith(f'_v{version}_'), migration.__name__


def test_leaked_debug_flags_and_retired_settings_are_dropped() -> None:
    settings: JsonObject = {
        VERSION_KEY: 3,
        '_runtime_proxy_debug': True,
        '_runtime_proxy_debug_mode': 'c',
        'auto_convert_anim_rig': False,
        'language': 'fr',
    }
    assert migrations.migrate(settings)
    assert settings[VERSION_KEY] == SETTINGS_VERSION
    assert settings['language'] == 'fr'
    assert not settings.keys() & {
        '_runtime_proxy_debug',
        '_runtime_proxy_debug_mode',
        'auto_convert_anim_rig',
    }


@pytest.mark.parametrize('version', [None, 4])
def test_existing_users_move_to_the_default_look_once(
    settings_file: Path, version: int | None
) -> None:
    stored: JsonObject = {
        'appearance_style': 'Fusion',
        'color_mode': 'Light',
        'accent_color': 'Teal',
    }
    if version is not None:
        stored[VERSION_KEY] = version
    settings_file.write_text(json.dumps(stored), encoding='utf-8')

    config = app_config_module.AppConfig.load()
    assert config.settings.appearance_style == 'Glass'
    assert config.settings.color_mode == DEFAULT_COLOR_MODE
    assert config.settings.accent_color == DEFAULT_ACCENT

    # Going back to the old look afterwards sticks
    config.settings.appearance_style = 'Fusion'
    config.settings.color_mode = 'Light'
    config.settings.accent_color = 'Teal'
    config.file.flush()
    settings = app_config_module.AppConfig.load().settings
    assert settings.appearance_style == 'Fusion'
    assert settings.color_mode == 'Light'
    assert settings.accent_color == 'Teal'
