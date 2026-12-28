"""What a restart, an elevation or a crash must not lose or undo."""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Never, cast
from unittest.mock import Mock

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from fleasion.app import elevation, restart, restart_handoff, tray as tray_module
from fleasion.app.cli import consume_launch_requests, parse_application_args
from fleasion.app.dialogs import startup as startup_dialogs
from fleasion.app.roblox_launch import roblox_uri_from_argv
from fleasion.app.shutdown import restore_modifications, unlock_modifications
from fleasion.app.single_instance import single_instance_state
from fleasion.app.tray import SystemTray
from fleasion.config import app_config as app_config_module
from fleasion.config.types import ProxyMode
from fleasion.utils.time_tracker import TimeTracker
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.app.dialogs.onboarding.preferences import StartupOptions
    from fleasion.config.app_config import AppConfig
    from fleasion.modifications import ModificationManager

_TOKEN = 'a' * 32


def _locked() -> Never:
    msg = 'The process cannot access the file because it is being used by another process'
    raise PermissionError(msg)


def _locked_write(_file: object) -> Never:
    _locked()


def _refuse(**_kwargs: object) -> bool:
    return False


def _tray(config: AppConfig) -> SystemTray:
    """A tray with only what restarting reads, so no icon is shown."""
    tray = SystemTray.__new__(SystemTray)
    tray.app_config = config
    tray.roblox_monitor = None
    tray.proxy_master = cast(
        'tray_module.ProxyMaster', SimpleNamespace(is_running=False, stop=lambda: None)
    )
    tray.dashboard_window = None
    tray.exit_app = lambda **_kwargs: None  # type: ignore[method-assign]
    tray.update_status = lambda: None  # type: ignore[method-assign]
    return tray


#
# A settings file another program holds open
#


def test_a_locked_settings_file_cancels_a_restart_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    config = config_with()
    restarts: list[dict[str, object]] = []

    def restarted(**kwargs: object) -> bool:
        restarts.append(kwargs)
        return True

    monkeypatch.setattr(config.file, '_write', _locked)
    monkeypatch.setattr(tray_module, 'restart_fleasion_normally', restarted)

    # The replacement would start with settings from before the change
    assert _tray(config).restart_fleasion() is False
    assert restarts == []


def test_a_locked_settings_file_cancels_an_elevation_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = config_with(proxy_features_enabled=False, proxy_mode='hosts')
    monkeypatch.setattr(config.file, '_write', _locked)
    monkeypatch.setattr(tray_module, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(tray_module, '_is_admin', lambda: False)
    monkeypatch.setattr(
        tray_module, '_relaunch_as_admin', lambda: pytest.fail('nothing to relaunch with')
    )

    _tray(config).set_proxy_features_enabled(True)

    assert not config.settings.proxy_features_enabled


def test_a_locked_settings_file_does_not_stop_first_time_setup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = config_with()
    monkeypatch.setattr(config.file, '_write', _locked)
    monkeypatch.setattr(
        startup_dialogs, 'desktop_integration', SimpleNamespace(sync_desktop_integration=_accept)
    )
    monkeypatch.setattr(startup_dialogs, 'autostart', SimpleNamespace(sync_autostart=_accept))
    options = SimpleNamespace(desktop_integration=True, run_on_boot=True)

    startup_dialogs.complete_first_time_setup(config, cast('StartupOptions', options))

    # Still waiting to be written, once the file is free again
    assert config.state.first_time_setup_complete
    assert config.file.has_pending_save
    config.file._cancel_pending_save()  # pyright: ignore[reportPrivateUsage]


def test_a_locked_settings_file_does_not_stop_a_build_without_rosemary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    saved = config_with(proxy_features_enabled=True).file
    saved.flush()

    # Such a build turns the proxy off in the file as soon as it loads it
    monkeypatch.setattr(app_config_module.Settings, 'proxy_supported', staticmethod(lambda: False))
    monkeypatch.setattr(app_config_module.SettingsFile, '_write', _locked_write)
    config = app_config_module.AppConfig.load(saved.path, tmp_path / 'configs')

    assert not config.settings.proxy_features_enabled
    config.file._cancel_pending_save()  # pyright: ignore[reportPrivateUsage]


def _accept(**_kwargs: object) -> bool:
    return True


#
# Arguments that only described one launch
#


def test_a_restart_does_not_repeat_what_one_launch_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = 'roblox-player:1+launchmode:play+gameinfo:ticket'
    launches: list[list[str]] = []

    def spawn(args: list[str], **_kwargs: object) -> object:
        launches.append(args)
        return object()

    monkeypatch.setattr(restart.sys, 'platform', 'linux')
    monkeypatch.setattr(restart.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(
        restart.sys, 'argv', ['fleasion', '--no-dashboard', '--proxy-debug', link]
    )
    monkeypatch.setattr(restart, 'spawn_trusted_command', spawn)

    consume_launch_requests()
    assert restart.restart_fleasion_normally()

    args = parse_application_args(launches[0][1:])
    assert not args.no_dashboard
    assert args.proxy_debug
    assert link not in launches[0]
    assert roblox_uri_from_argv() is None

    # Elevating later must not repeat them either
    assert elevation.sys.argv == ['fleasion', '--proxy-debug']


#
# Time spent in Fleasion
#


def test_a_restart_hands_over_the_time_spent_so_far(monkeypatch: pytest.MonkeyPatch) -> None:
    config = config_with(time_wasted_seconds=100)
    saved: list[object] = []

    def restarted(**_kwargs: object) -> bool:
        saved.append(json.loads(config.file.path.read_text())['time_wasted_seconds'])
        return True

    tracker = TimeTracker()
    now = [0.0]
    monkeypatch.setattr(time, 'monotonic', lambda: now[0])
    tracker.init(config.state.time_wasted_seconds)
    now[0] = 3600.0
    monkeypatch.setattr(tray_module, 'time_tracker', tracker)
    monkeypatch.setattr(tray_module, 'restart_fleasion_normally', restarted)

    assert _tray(config).restart_fleasion()
    assert saved == [3700]


def test_time_is_saved_while_running_so_a_crash_loses_little(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    config = config_with(time_wasted_seconds=100)
    tracker = TimeTracker()
    now = [0.0]
    monkeypatch.setattr(time, 'monotonic', lambda: now[0])
    tracker.init(config.state.time_wasted_seconds)
    timer: QTimer = tracker.save_regularly(config.state, app)

    now[0] = 600.0
    timer.timeout.emit()

    assert timer.isActive()
    assert config.state.time_wasted_seconds == 700
    timer.stop()


#
# Modifications after a verified restart
#


def _modifications(restored: list[str]) -> ModificationManager:
    manager = SimpleNamespace(
        clear_managed_file_read_only=lambda: restored.append('unlocked'),
        restore_all=lambda: restored.append('all'),
    )
    return cast('ModificationManager', manager)


def test_a_normal_exit_restores_the_modifications(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(single_instance_state, 'handed_over', False)
    restored: list[str] = []

    unlock_modifications(_modifications(restored))
    restore_modifications(_modifications(restored))

    assert restored == ['unlocked', 'all']


def test_a_replaced_process_leaves_the_modifications_to_the_new_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = os.getpid()

    def marker(_token: str, _phase: str, **_kwargs: object) -> int:
        return pid

    def write(_token: str, _phase: str, _value: int) -> bool:
        return True

    monkeypatch.setattr(single_instance_state, 'handed_over', False)
    monkeypatch.setattr(restart_handoff, 'wait_for_restart_marker', marker)
    monkeypatch.setattr(restart_handoff, 'write_restart_handoff_marker', write)
    monkeypatch.setattr(
        restart_handoff, 'suspend_single_instance_for_handoff', Mock(return_value=True)
    )

    assert restart_handoff.run_restart_handoff_parent(
        _TOKEN, pid, is_launcher_alive=lambda: True, terminate_launcher=lambda: None
    )
    restored: list[str] = []
    unlock_modifications(_modifications(restored))
    restore_modifications(_modifications(restored))

    assert restored == []


@pytest.mark.parametrize('mode', list(ProxyMode))
def test_a_failed_restart_still_restores_them_on_exit(
    monkeypatch: pytest.MonkeyPatch, mode: ProxyMode
) -> None:
    monkeypatch.setattr(single_instance_state, 'handed_over', False)
    monkeypatch.setattr(tray_module, 'restart_fleasion_normally', _refuse)
    assert _tray(config_with(proxy_mode=mode.value)).restart_fleasion() is False

    restored: list[str] = []
    restore_modifications(_modifications(restored))

    assert restored == ['all']
