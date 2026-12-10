"""Managed macOS supports both Env Proxy and the privileged hosts helper."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.config import manager as config_module
from fleasion.gui.settings_tab import SettingsTab
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate


def test_managed_macos_proxy_mode_is_selectable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if QApplication.instance() is None:
        QApplication([])
    monkeypatch.setattr(config_module.sys, 'platform', 'darwin')
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', True)
    storage = tmp_path / 'config'
    monkeypatch.setattr(config_module, 'CONFIG_DIR', storage)
    monkeypatch.setattr(config_module, 'CONFIG_FILE', storage / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', storage / 'configs')
    config = config_module.ConfigManager()
    config.macos_rosemary_enabled = True
    tab = SettingsTab(config)
    try:
        combo = tab._proxy_mode_combo  # pyright: ignore[reportPrivateUsage]
        assert combo.isEnabled()
        assert combo.findData('hosts') >= 0
        assert combo.findData('env') >= 0
        tab.refresh_from_config()
        assert combo.isEnabled()
    finally:
        tab.close()
        tab.deleteLater()
