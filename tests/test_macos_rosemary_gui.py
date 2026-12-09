"""macOS-only footer launch and opt-in proxy settings remain visible and safe."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QPushButton

from fleasion.proxy.runtime.linux_client import LinuxClientSession
from fleasion.config import manager as config_module
from fleasion.gui import replacer_config as replacer_module
from fleasion.gui.settings_tab import SettingsTab
from fleasion.proxy import master as proxy_module
from fleasion.proxy.system import host_os
from fleasion.utils import macos_rosemary_gate
from fleasion.gui.replacer_config import ReplacerConfigWindow
from fleasion.localization import tr

if TYPE_CHECKING:
    from pathlib import Path


def test_production_macos_rosemary_gate_enabled() -> None:
    """Production builds expose the user-consented managed launcher."""
    assert macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE is True


@pytest.fixture(autouse=True)
def enable_managed_gui_for_internal_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', True)


@pytest.fixture
def config_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / 'FleasionNT'
    monkeypatch.setattr(config_module, 'CONFIG_DIR', root)
    monkeypatch.setattr(config_module, 'CONFIG_FILE', root / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', root / 'configs')
    return root


def test_mac_proxy_preference_is_independent_of_managed_launch_opt_in(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as macos:
        macos.setattr(config_module.sys, 'platform', 'darwin')
        config = config_module.ConfigManager()
        assert config.macos_rosemary_enabled is False
        assert config.proxy_features_enabled is True
        assert config.settings['proxy_features_enabled'] is True
        assert 'macos_rosemary_enabled' not in config.settings
        config.proxy_features_enabled = False
        assert config.proxy_features_enabled is False
        assert config.macos_rosemary_enabled is False
        config.proxy_features_enabled = True
        assert config.proxy_features_enabled is True
        assert config.macos_rosemary_enabled is False
        config.macos_rosemary_enabled = True
        reloaded = config_module.ConfigManager()
        assert reloaded.macos_rosemary_enabled is True
        assert reloaded.proxy_features_enabled is True
        reloaded.macos_rosemary_enabled = False
        assert reloaded.proxy_features_enabled is True


def test_production_macos_preserves_existing_proxy_preference_without_migration(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    import json

    file = config_paths / 'settings.json'
    config_paths.mkdir(parents=True)
    file.write_text(json.dumps({'proxy_features_enabled': False}), encoding='utf-8')
    with monkeypatch.context() as macos:
        macos.setattr(config_module.sys, 'platform', 'darwin')
        config = config_module.ConfigManager()
        assert config.settings['proxy_features_enabled'] is False
        assert config.proxy_features_enabled is False
        assert config.macos_rosemary_enabled is False
        assert 'macos_rosemary_enabled' not in config.settings
        assert json.loads(file.read_text(encoding='utf-8'))['proxy_features_enabled'] is False


def test_production_mac_proxy_remains_unstarted_before_managed_launch(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as macos:
        macos.setattr(config_module.sys, 'platform', 'darwin')
        config = config_module.ConfigManager()
        assert config.settings['proxy_features_enabled'] is True
        assert not config.macos_rosemary_enabled
        macos.setattr(host_os, 'IS_MACOS', True)
        proxy = proxy_module.ProxyMaster.__new__(proxy_module.ProxyMaster)
        proxy.linux_client = LinuxClientSession(None)
        proxy.config_manager = config
        proxy.start()
        assert not hasattr(proxy, '_thread')


def test_production_macos_settings_enable_after_managed_launch_opt_in(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    with monkeypatch.context() as macos:
        macos.setattr(config_module.sys, 'platform', 'darwin')
        config = config_module.ConfigManager()
        settings = SettingsTab(config)
        proxy_toggle = getattr(settings, '_proxy_features_chk')
        warning = getattr(settings, '_proxy_warning_label')
        assert proxy_toggle.isEnabled()
        assert proxy_toggle.isChecked()
        assert warning.isHidden()
        settings.refresh_from_config()
        assert proxy_toggle.isEnabled()
        assert proxy_toggle.isChecked()
        config.proxy_features_enabled = False
        settings.refresh_from_config()
        assert proxy_toggle.isEnabled()
        assert not proxy_toggle.isChecked()
        config.macos_rosemary_enabled = True
        settings.refresh_from_config()
        assert proxy_toggle.isEnabled()
        assert not proxy_toggle.isChecked()
        settings.close()
    app.processEvents()


def test_replacer_footer_has_managed_roblox_button_only_on_mac(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    with monkeypatch.context() as macos:
        macos.setattr(replacer_module.sys, 'platform', 'darwin')
        config = config_module.ConfigManager()
        window = ReplacerConfigWindow(config)
        button = window.findChild(QPushButton, 'LaunchRobloxWithFleasion')
        assert button is not None
        assert button.text() == tr('macos_rosemary.button')
        assert button.isEnabled()
        assert hasattr(window, '_macos_rosemary_launch')
        window.close()
    with monkeypatch.context() as linux:
        linux.setattr(replacer_module.sys, 'platform', 'linux')
        other = ReplacerConfigWindow(config_module.ConfigManager())
        assert other.findChild(QPushButton, 'LaunchRobloxWithFleasion') is None
        other.close()
    app.processEvents()


def test_mac_replacer_profiles_remain_editable_before_first_managed_launch(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    with monkeypatch.context() as macos:
        macos.setattr(replacer_module.sys, 'platform', 'darwin')
        macos.setattr(config_module.sys, 'platform', 'darwin')
        config = config_module.ConfigManager()
        assert not config.macos_rosemary_enabled
        config.proxy_features_enabled = False
        window = ReplacerConfigWindow(config)
        window.show()
        app.processEvents()
        gate = window._replacer_top_proxy_gate  # pyright: ignore[reportPrivateUsage]
        assert gate._content.isEnabled()  # pyright: ignore[reportPrivateUsage]
        assert not gate._overlay.isVisible()  # pyright: ignore[reportPrivateUsage]
        # The proxy-only controls still reflect the user's disabled preference
        assert not window._env_proxy_effective_enabled()  # pyright: ignore[reportPrivateUsage]
        assert config.proxy_features_enabled is False
        assert config.macos_rosemary_enabled is False
        window.close()
    app.processEvents()


def test_dormant_macos_gui_hides_managed_launch(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', False)
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    with monkeypatch.context() as macos:
        macos.setattr(replacer_module.sys, 'platform', 'darwin')
        macos.setattr(config_module.sys, 'platform', 'darwin')
        config = config_module.ConfigManager()
        window = ReplacerConfigWindow(config)
        assert window.findChild(QPushButton, 'LaunchRobloxWithFleasion') is None
        assert not hasattr(window, '_macos_rosemary_launch')
        assert config.proxy_features_enabled is False
        window.close()
    app.processEvents()
