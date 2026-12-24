"""Native macOS stays usable without any proxy or certificate patching."""

from __future__ import annotations

import sys
import json
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QWidget

from libfleasion.keyscan import StopToken

from tests.proxy_fakes import attach_runtime
from fleasion.config.migrations import SETTINGS_VERSION, VERSION_KEY
from fleasion.config.settings import Settings
from fleasion.app import tray as tray_module
from fleasion.app.dialogs.startup import prepare_env_proxy_migration
from fleasion.config import app_config as config_module
from fleasion.gui.settings_tab import SettingsTab
from fleasion.localization import tr
from fleasion.proxy import master as proxy_module
from fleasion.proxy.system import host_os
from fleasion.proxy.transport import splice_keys
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.utils.macos.rosemary import launcher as managed_launcher
from fleasion.config.types import ProxyMode

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def simulate_dormant_macos_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the disabled fallback independently of the production default."""
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', False)


@pytest.fixture
def config_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    config_dir = tmp_path / 'settings'
    monkeypatch.setattr(config_module, 'CONFIG_FILE', config_dir / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', config_dir / 'configs')
    return config_dir / 'settings.json'


def test_macos_proxy_cannot_be_enabled_even_with_stale_settings(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    config_paths.parent.mkdir(parents=True)
    # Saved by this build, so only the explicit revocation, not a migration, writes the file
    config_paths.write_text(
        json.dumps({VERSION_KEY: SETTINGS_VERSION, 'proxy_features_enabled': True}),
        encoding='utf-8',
    )

    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        assert config.settings.proxy_features_enabled is False
        assert json.loads(config_paths.read_text(encoding='utf-8'))['proxy_features_enabled'] is False

        config.settings.proxy_features_enabled = True
        assert config.settings.proxy_features_enabled is False
        config.settings.proxy_features_enabled = True
        assert config.settings.proxy_features_enabled is False

    with monkeypatch.context() as linux:
        linux.setattr(sys, 'platform', 'linux')
        config.settings.proxy_features_enabled = True
        assert config.settings.proxy_features_enabled is True


def test_macos_proxy_master_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    proxy = proxy_module.ProxyMaster.__new__(proxy_module.ProxyMaster)
    attach_runtime(proxy)
    monkeypatch.setattr(host_os, 'IS_MACOS', True)

    proxy.start()

    assert vars(proxy)['_thread'] is None


def test_macos_proxy_settings_are_not_interactive(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])

    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        settings = SettingsTab(config)
        toggle = cast('QCheckBox', getattr(settings, '_proxy_features_chk'))
        mode = cast('QWidget', getattr(settings, '_proxy_mode_combo'))
        upstream = cast('QWidget', getattr(settings, '_upstream_mode_combo'))
        message = cast('QLabel', getattr(settings, '_proxy_warning_label'))
        assert toggle.isChecked() is False
        assert toggle.isEnabled() is False
        assert mode.isEnabled() is False
        assert upstream.isEnabled() is False
        assert message.text() == tr('settings.proxy.macos_unavailable')
        section = message.parentWidget()
        assert section is not None
        assert section.maximumHeight() > 0
        settings.close()


def test_macos_tray_cannot_bypass_disabled_proxy(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        calls: list[str] = []

        class StubProxy:
            def start(self) -> None:
                calls.append('start')

            def stop(self) -> None:
                calls.append('stop')

        tray = tray_module.SystemTray.__new__(tray_module.SystemTray)
        tray.app_config = config
        tray.proxy_master = StubProxy()  # type: ignore[assignment]
        tray.dashboard_window = None
        monkeypatch.setattr(tray, 'update_status', lambda: None)
        def run_synchronously[T](action: Callable[[], T]) -> Callable[[], T]:
            return action

        monkeypatch.setattr(tray_module, 'run_in_thread', run_synchronously)

        tray.set_proxy_features_enabled(True)

        assert config.settings.proxy_features_enabled is False
        assert calls == ['stop']


def test_macos_skips_obsolete_env_proxy_migration(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        config.settings.proxy_mode = ProxyMode.HOSTS
        assert config.state.env_proxy_migration_v1_complete is False

        assert prepare_env_proxy_migration(config) is False
        assert config.state.env_proxy_migration_v1_complete is True
        assert config.settings.proxy_mode == 'hosts'


def test_env_proxy_migration_persists_silently_and_preserves_later_choice(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as linux:
        linux.setattr(sys, 'platform', 'linux')
        config = config_module.AppConfig.load()
        config.state.first_time_setup_complete = True
        config.settings.proxy_mode = ProxyMode.HOSTS

        assert prepare_env_proxy_migration(config) is True
        assert config.settings.proxy_mode == 'env'
        assert config.state.env_proxy_migration_v1_complete is True

        config.file.flush()
        reloaded = config_module.AppConfig.load()
        assert reloaded.settings.proxy_mode == 'env'
        assert reloaded.state.env_proxy_migration_v1_complete is True

        reloaded.settings.proxy_mode = ProxyMode.HOSTS
        assert prepare_env_proxy_migration(reloaded) is False
        reloaded.file.flush()
        assert config_module.AppConfig.load().settings.proxy_mode == 'hosts'


def test_stale_managed_rosemary_opt_in_is_revoked_until_rendering_is_ready(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    assert macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE is False
    config_paths.parent.mkdir(parents=True)
    config_paths.write_text(
        json.dumps(
            {
                VERSION_KEY: SETTINGS_VERSION,
                'proxy_features_enabled': True,
                'macos_rosemary_enabled': True,
            }
        ),
        encoding='utf-8',
    )
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        assert config.settings.macos_rosemary_enabled is False
        assert config.settings.proxy_features_enabled is False
        assert json.loads(config_paths.read_text(encoding='utf-8')) == config.file.stored()
        assert config.settings.proxy_features_enabled is False
        assert config.settings.macos_rosemary_enabled is False
        config.settings.macos_rosemary_enabled = True
        config.settings.proxy_features_enabled = True
        assert config.settings.macos_rosemary_enabled is False
        assert config.settings.proxy_features_enabled is False

        # A later build with Rosemary doesn't quietly bring the old opt-in back
        macos.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', True)
        reloaded = config_module.AppConfig.load()
        assert reloaded.settings.macos_rosemary_enabled is False
        assert reloaded.settings.proxy_features_enabled is False


def test_dormant_macos_proxy_rejects_direct_stale_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE is False
    monkeypatch.setattr(host_os, 'IS_MACOS', True)
    proxy = proxy_module.ProxyMaster.__new__(proxy_module.ProxyMaster)
    attach_runtime(proxy)
    proxy.settings = Settings(macos_rosemary_enabled=True)
    proxy.start()
    assert vars(proxy)['_thread'] is None
    assert proxy._use_splice_transport() is False


def test_dormant_macos_does_not_scan_guest_memory_for_tls_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(splice_keys.sys, 'platform', 'darwin')
    from fleasion.utils.macos.rosemary import memory as macos_rosemary_memory

    monkeypatch.setattr(
        macos_rosemary_memory,
        'scan_active',
        lambda **_kwargs: pytest.fail('disabled macOS attempted memory IPC'),
    )
    assert splice_keys.KeyProvider()._read((b'\x00' * 32,), StopToken()) == {}  # pyright: ignore[reportPrivateUsage]


def test_disabled_startup_does_not_import_macos_rosemary_memory() -> None:
    """Regular app imports must not register experimental memory cleanup."""
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            '-c',
            'import sys; import fleasion.app.core; '
            'assert not ({'
            '"fleasion.utils.macos.rosemary.memory", '
            '"fleasion.utils.macos.rosemary.installer", '
            '"fleasion.utils.macos.rosemary.launcher", '
            '"fleasion.gui.macos_rosemary_launch"'
            '} & set(sys.modules))',
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_dormant_settings_add_no_new_default_keys(
    monkeypatch: pytest.MonkeyPatch, config_paths: Path
) -> None:
    with monkeypatch.context() as macos:
        macos.setattr(sys, 'platform', 'darwin')
        config = config_module.AppConfig.load()
        assert config.settings.proxy_features_enabled is False
        assert 'macos_rosemary_enabled' not in config.file.stored()
        assert 'macos_rosemary_notice_shown' not in config.file.stored()
        assert config_paths.is_file()
        on_disk = json.loads(config_paths.read_text(encoding='utf-8'))
        assert 'macos_rosemary_enabled' not in on_disk
        assert 'macos_rosemary_notice_shown' not in on_disk
