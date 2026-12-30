"""Keeps a modification manager inside the folder of its test."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.modifications import manager as modifications_manager
from fleasion.modifications.global_settings_manager import GlobalSettingsManager

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def use_config_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Make managers keep their data in ``tmp_path / 'config'``, and find no user settings."""
    config = tmp_path / 'config'
    config.mkdir()
    monkeypatch.setattr(modifications_manager, 'MODIFICATIONS_JSON', config / 'modifications.json')
    monkeypatch.setattr(modifications_manager, 'MOD_ORIGINALS_DIR', config / 'ModOriginals')
    monkeypatch.setattr(modifications_manager, 'MOD_CACHE_DIR', config / 'ModCache')
    monkeypatch.setattr(modifications_manager, 'READ_ONLY_STATE_FILE', config / 'modes.json')
    no_dirs: list[Path] = []
    monkeypatch.setattr(
        GlobalSettingsManager, '_find_all_user_roblox_dirs', staticmethod(lambda: no_dirs)
    )
    return config
