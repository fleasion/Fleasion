from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from fleasion.config.app_config import AppConfig
from fleasion.config.settings import Settings
from fleasion.config.settings_file import SettingsFile
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_app_config_load_reads_both_locations(tmp_path: Path) -> None:
    (tmp_path / 'settings.json').write_text('{"always_on_top": true}')
    config = AppConfig.load(tmp_path / 'settings.json', tmp_path / 'configs')
    assert config.settings.always_on_top is True


def test_reset_replaces_the_file_with_defaults(tmp_path: Path) -> None:
    path = tmp_path / 'settings.json'
    path.write_text('{"always_on_top": true}')
    SettingsFile.reset(path)
    assert SettingsFile.read_preferences(path) == Settings()


def test_read_preferences_never_rewrites_the_file(tmp_path: Path) -> None:
    path = tmp_path / 'settings.json'
    raw = '{"always_on_top": true, "theme": "Dark"}'.encode('utf-16')
    path.write_bytes(raw)
    assert SettingsFile.read_preferences(path).always_on_top is True
    assert path.read_bytes() == raw


def test_gated_settings_read_off_on_builds_without_rosemary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', False)
    settings = Settings(proxy_features_enabled=True, macos_rosemary_enabled=True)
    assert settings.proxy_features_enabled is False
    assert settings.macos_rosemary_enabled is False
