"""Which Player exits clear the cache on their own, and what that must leave open."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.app import roblox_monitor as monitor_module
from fleasion.app.roblox_monitor import RobloxExitMonitor
from fleasion.config.types import ProxyMode
from fleasion.utils.cache_deletion import CacheDeletion
from fleasion.utils.linux.client_keys import RosemaryProxyStatus
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fleasion.proxy.master import ProxyMaster
    from fleasion.proxy.runtime.env_lifecycle import EnvProxyLifecycleController
    from fleasion.utils.macos.desktop import MacOSRobloxPlayerLaunch

# pyright: reportPrivateUsage=false


class _Player:
    """A Player whose exits the monitor sees only when it checks."""

    def __init__(self) -> None:
        self.running = True


class _Lifecycle:
    owns_player = False
    operation_in_progress = False

    def __init__(self, relaunch: Callable[[], None]) -> None:
        self._relaunch = relaunch

    def handle_player_launch(self, *_args: object) -> bool:
        self._relaunch()
        return True

    handle_intercepted_player_launch = handle_player_launch

    def consume_intentional_player_exit(self, _observed_at: float) -> bool:
        return False

    def note_unexpected_player_exit(self) -> None:
        return None


def _no_wait(_seconds: float) -> None:
    return None


def _run_now[**P](function: Callable[P, object]) -> Callable[P, object]:
    return function


@pytest.fixture
def player(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Player]:
    app = QApplication.instance() or QApplication([])
    player = _Player()
    monkeypatch.setattr(monitor_module, 'is_roblox_running', lambda: player.running)
    monkeypatch.setattr(monitor_module, 'is_studio_running', lambda: False)
    monkeypatch.setattr(monitor_module, 'run_in_thread', _run_now)
    monkeypatch.setattr(monitor_module.time, 'sleep', _no_wait)
    yield player
    app.processEvents()


@pytest.fixture
def cleared(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """One entry for every time the cache was cleared."""
    cleared: list[bool] = []

    def delete_cache(*, terminate_running: bool = True) -> CacheDeletion:
        cleared.append(terminate_running)
        return CacheDeletion([], complete=True)

    monkeypatch.setattr(monitor_module, 'delete_cache', delete_cache)
    return cleared


def _monitor() -> RobloxExitMonitor:
    config = config_with(
        proxy_mode=ProxyMode.ENV, proxy_features_enabled=True, auto_delete_cache_on_exit=True
    )
    monitor = RobloxExitMonitor(config)
    monitor.mark_player_running_at_startup()
    return monitor


#
# Fleasion replaces the Player itself
#


@pytest.mark.parametrize('route', ['stud', 'macos-link'])
@pytest.mark.parametrize('gap_seen', [True, False], ids=['gap-seen', 'gap-missed'])
def test_only_the_players_own_replacement_keeps_the_cache(
    monkeypatch: pytest.MonkeyPatch,
    player: _Player,
    cleared: list[bool],
    route: str,
    gap_seen: bool,
) -> None:
    monitor = _monitor()

    def relaunch() -> None:
        player.running = False
        if gap_seen:
            monitor._check_roblox_status_locked()
        player.running = True

    monitor.env_lifecycle = cast('EnvProxyLifecycleController', _Lifecycle(relaunch))
    if route == 'stud':
        _launch_through_stud(monkeypatch, monitor)
    else:
        launch = SimpleNamespace(pid=123, executable_path='/Applications/RobloxPlayer')
        monitor._handle_macos_uri_interception(
            cast('MacOSRobloxPlayerLaunch', launch), 'roblox-player:1'
        )
    assert cleared == []

    # The replacement keeps playing until the user closes it
    monitor.mark_player_running_at_startup()
    player.running = False
    monitor._check_roblox_status_locked()

    assert len(cleared) == 1
    monitor.stop()


def _ignore(_value: object) -> None:
    return None


def _unproxied(_url: str) -> RosemaryProxyStatus:
    return RosemaryProxyStatus.MISSING


def _launch_through_stud(monkeypatch: pytest.MonkeyPatch, monitor: RobloxExitMonitor) -> None:
    monitor._proxy_master = cast(
        'ProxyMaster',
        SimpleNamespace(
            roblox_env_proxy_url=lambda: 'http://127.0.0.1:58443',
            set_roblox_player_running=_ignore,
        ),
    )
    stud = SimpleNamespace(stud_managed=True)
    monkeypatch.setattr(monitor_module, 'get_selected_linux_client_installation', lambda: stud)
    monkeypatch.setattr(monitor_module, 'selected_linux_client_app_id', lambda: 'rosemary')
    monkeypatch.setattr(monitor_module, 'get_roblox_player_exe_path', lambda: Path('RobloxPlayer'))
    monkeypatch.setattr(
        'fleasion.utils.linux.desktop.running_rosemary_proxy_status', _unproxied
    )
    monkeypatch.setattr(monitor_module.sys, 'platform', 'linux')
    monitor._handle_player_launch_detected()


#
# Another Player is open on macOS
#


def test_macos_asks_for_a_clear_that_closes_no_player(
    monkeypatch: pytest.MonkeyPatch, player: _Player, cleared: list[bool]
) -> None:
    monitor = _monitor()
    monkeypatch.setattr(monitor_module.sys, 'platform', 'darwin')
    player.running = False

    monitor._delete_cache_background()

    # Closing a Player that opened meanwhile would need terminate_running
    assert cleared == [False]
