"""macOS-only footer launch and opt-in proxy settings remain visible and safe."""

from __future__ import annotations

import importlib
import os
import sys
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QPushButton

from tests.proxy_fakes import attach_runtime
from fleasion.config import app_config as config_module
from fleasion.gui import dashboard as dashboard_module
from fleasion.gui.settings_tab import SettingsTab
from fleasion.proxy import master as proxy_module
from fleasion.proxy.system import host_os
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.gui.dashboard import DashboardWindow
from fleasion.gui.macos_rosemary_launch import ManagedRobloxLaunch
from fleasion.localization import tr

# Loaded under the real platform: its ctypes imports fail on Linux once the
# tests pretend sys.platform is darwin
importlib.import_module('fleasion.gui.macos_rosemary_launch')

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
    monkeypatch.setattr(config_module, 'CONFIG_FILE', root / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', root / 'configs')
    return root


def test_mac_proxy_preference_is_independent_of_managed_launch_opt_in(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        assert config.settings.macos_rosemary_enabled is False
        assert config.settings.proxy_features_enabled is True
        assert config.settings.proxy_features_enabled is True
        assert 'macos_rosemary_enabled' not in config.file.stored()
        config.settings.proxy_features_enabled = False
        assert config.settings.proxy_features_enabled is False
        assert config.settings.macos_rosemary_enabled is False
        config.settings.proxy_features_enabled = True
        assert config.settings.proxy_features_enabled is True
        assert config.settings.macos_rosemary_enabled is False
        config.settings.macos_rosemary_enabled = True
        config.file.flush()
        reloaded = config_module.AppConfig.load()
        assert reloaded.settings.macos_rosemary_enabled is True
        assert reloaded.settings.proxy_features_enabled is True
        reloaded.settings.macos_rosemary_enabled = False
        assert reloaded.settings.proxy_features_enabled is True


def test_production_macos_preserves_existing_proxy_preference_without_migration(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    import json

    file = config_paths / 'settings.json'
    config_paths.mkdir(parents=True)
    file.write_text(json.dumps({'proxy_features_enabled': False}), encoding='utf-8')
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        assert config.settings.proxy_features_enabled is False
        assert config.settings.proxy_features_enabled is False
        assert config.settings.macos_rosemary_enabled is False
        assert 'macos_rosemary_enabled' not in config.file.stored()
        assert json.loads(file.read_text(encoding='utf-8'))['proxy_features_enabled'] is False


def test_production_mac_proxy_remains_unstarted_before_managed_launch(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        assert config.settings.proxy_features_enabled is True
        assert not config.settings.macos_rosemary_enabled
        macos.setattr(host_os, 'IS_MACOS', True)
        proxy = proxy_module.ProxyMaster.__new__(proxy_module.ProxyMaster)
        attach_runtime(proxy)
        proxy.settings = config.settings
        proxy.start()
        assert vars(proxy)['_thread'] is None


def test_production_macos_settings_enable_after_managed_launch_opt_in(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        settings = SettingsTab(config)
        proxy_toggle = getattr(settings, '_proxy_features_chk')
        warning = getattr(settings, '_proxy_warning_label')
        assert proxy_toggle.isEnabled()
        assert proxy_toggle.isChecked()
        assert warning.isHidden()
        config.settings.proxy_features_enabled = False
        assert proxy_toggle.isEnabled()
        assert not proxy_toggle.isChecked()
        config.settings.macos_rosemary_enabled = True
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
        macos.setattr(dashboard_module.sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        window = DashboardWindow(config)
        button = window.findChild(QPushButton, 'LaunchRobloxWithFleasion')
        assert button is not None
        assert button.text() == tr('macos_rosemary.button')
        assert button.isEnabled()

        # The other tabs look the launcher up on their window
        launcher = window._macos_rosemary_launch  # pyright: ignore[reportPrivateUsage]
        assert isinstance(launcher, ManagedRobloxLaunch)
        assert launcher.parent() is window

        window.close()
        window.deleteLater()
    with monkeypatch.context() as linux:
        linux.setattr(dashboard_module.sys, 'platform', 'linux')
        other = DashboardWindow(config_module.AppConfig.load())
        assert other.findChild(QPushButton, 'LaunchRobloxWithFleasion') is None
        other.close()
        other.deleteLater()
    app.processEvents()


def test_mac_replacer_profiles_remain_editable_before_first_managed_launch(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    with monkeypatch.context() as macos:
        macos.setattr(dashboard_module.sys, 'platform', 'darwin')
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        assert not config.settings.macos_rosemary_enabled
        config.settings.proxy_features_enabled = False
        window = DashboardWindow(config)
        window.show()
        app.processEvents()
        gate = window.replacer_tab._top_proxy_gate  # pyright: ignore[reportPrivateUsage]
        assert gate._content.isEnabled()  # pyright: ignore[reportPrivateUsage]
        assert not gate._overlay.isVisible()  # pyright: ignore[reportPrivateUsage]
        # The proxy-only controls still reflect the user's disabled preference
        assert not window._env_proxy_effective_enabled()  # pyright: ignore[reportPrivateUsage]
        assert config.settings.proxy_features_enabled is False
        assert config.settings.macos_rosemary_enabled is False
        window.close()
        window.deleteLater()
    app.processEvents()


def test_dormant_macos_gui_hides_managed_launch(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', False)
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    with monkeypatch.context() as macos:
        macos.setattr(dashboard_module.sys, 'platform', 'darwin')
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        window = DashboardWindow(config)
        assert window.findChild(QPushButton, 'LaunchRobloxWithFleasion') is None
        assert window._macos_rosemary_launch is None  # pyright: ignore[reportPrivateUsage]
        assert config.settings.proxy_features_enabled is False
        window.close()
        window.deleteLater()
    app.processEvents()
