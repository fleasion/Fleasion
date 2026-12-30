"""The setting decides whether a Player already in a game is restarted when Fleasion starts."""

from __future__ import annotations

import math
import os
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from fleasion.app import roblox_monitor as monitor_module
from fleasion.app.roblox_monitor import RobloxExitMonitor
from fleasion.config.types import ProxyMode
from fleasion.utils.cache_deletion import CacheDeletion
from fleasion.utils.windows.env_proxy_players import EnvProxyPlayers, PlayerProcesses
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from PySide6.QtWidgets import QApplication

    from fleasion.proxy.master import ProxyMaster
    from fleasion.proxy.runtime.env_lifecycle import EnvProxyLifecycleController

# pyright: reportPrivateUsage=false

_EXE = Path('RobloxPlayerBeta.exe')


class _Windows:
    """The Players on a fake PC by PID, with their age in seconds."""

    def __init__(self) -> None:
        self.ages: dict[int, float] = {}
        self.closed: list[int] = []
        self.cleared: list[bool] = []
        self.logged: list[str] = []
        self.env_proxy_players = EnvProxyPlayers(
            PlayerProcesses(
                running_pids=lambda: list(self.ages),
                is_running=lambda pid: pid in self.ages,
                parent_pid=lambda _pid: 1,
                exe_path=lambda _pid: _EXE,
                is_package_exe=lambda _exe_path: False,
            )
        )

    def player_age_seconds(self, pid: int) -> float:
        return self.ages[pid]

    def is_env_proxy_relaunched_player_running(self) -> bool:
        return self.env_proxy_players.running_owned() is not None

    def is_roblox_gdk_exe_path(self, _exe_path: Path) -> bool:
        return False

    def delete_cache(self, *, terminate_running: bool = True) -> CacheDeletion:
        self.cleared.append(terminate_running)
        return CacheDeletion([], complete=True)

    def log(self, _category: str, message: str) -> None:
        self.logged.append(message)

    @property
    def notices(self) -> list[str]:
        return [message for message in self.logged if 'until it is reopened' in message]


class _Lifecycle:
    operation_in_progress = False

    def __init__(self, windows: _Windows, *, owns_player: bool) -> None:
        self._windows = windows
        self.owns_player = owns_player

    def handle_player_launch(self, _exe_path: Path | None) -> bool:
        players = self._windows.env_proxy_players
        pid = min(players.find_new())
        del self._windows.ages[pid]
        self._windows.closed.append(pid)
        self._windows.ages[pid + 1000] = 0.0
        players.record_relaunch(pid, pid + 1000, str(_EXE))
        return True

    def consume_intentional_player_exit(self, _observed_at: float) -> bool:
        return False

    def note_unexpected_player_exit(self) -> None:
        self.owns_player = False


def _run_now[**P](function: Callable[P, object]) -> Callable[P, object]:
    return function


def _no_wait(_seconds: float) -> None:
    return None


@pytest.fixture
def windows(qapp: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Windows]:
    windows = _Windows()
    monkeypatch.setattr(monitor_module, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(monitor_module, '_platform_windows', windows)
    monkeypatch.setattr(monitor_module, 'is_roblox_running', lambda: bool(windows.ages))
    monkeypatch.setattr(monitor_module, 'is_studio_running', lambda: False)
    monkeypatch.setattr(monitor_module, 'get_roblox_player_exe_path', lambda: _EXE)
    monkeypatch.setattr(monitor_module, 'delete_cache', windows.delete_cache)
    monkeypatch.setattr(monitor_module, 'log_buffer', SimpleNamespace(log=windows.log))
    monkeypatch.setattr(monitor_module, 'run_in_thread', _run_now)
    monkeypatch.setattr(monitor_module.time, 'sleep', _no_wait)
    yield windows
    qapp.processEvents()


def _ignore_running(_running: bool) -> None:
    return None


def _start_fleasion(
    windows: _Windows, *, adopts_player: bool = False, closes_on_open: bool = False
) -> RobloxExitMonitor:
    config = config_with(
        proxy_mode=ProxyMode.ENV,
        proxy_features_enabled=True,
        auto_delete_cache_on_exit=True,
        close_scraped_games_on_open=closes_on_open,
    )
    proxy = SimpleNamespace(set_roblox_player_running=_ignore_running)
    return RobloxExitMonitor(
        config,
        cast('ProxyMaster', proxy),
        env_lifecycle=cast(
            'EnvProxyLifecycleController', _Lifecycle(windows, owns_player=adopts_player)
        ),
    )


def _check(monitor: RobloxExitMonitor, times: int = 1) -> None:
    for _ in range(times):
        monitor._check_roblox_status_locked()


@pytest.mark.parametrize('age', [3600.0, 5.1, math.inf], ids=['hour', 'just-over', 'unreadable'])
def test_player_open_before_fleasion_is_left_alone(windows: _Windows, age: float) -> None:
    windows.ages[10] = age
    _check(_start_fleasion(windows), times=3)

    assert windows.closed == []
    assert len(windows.notices) == 1


def test_player_open_before_fleasion_is_restarted_when_the_user_wants_that(
    windows: _Windows,
) -> None:
    windows.ages[10] = 3600.0
    _check(_start_fleasion(windows, closes_on_open=True), times=3)

    assert windows.closed == [10]
    assert windows.notices == []


def test_every_open_player_is_restarted_when_the_user_wants_that(windows: _Windows) -> None:
    windows.ages |= {10: 3600.0, 20: 3500.0, 30: 3400.0}
    monitor = _start_fleasion(windows, closes_on_open=True)
    _check(monitor, times=5)
    assert windows.closed == [10, 20, 30]

    # Only those that were open already, not one that is found late
    windows.ages[40] = 60.0
    _check(monitor, times=2)
    assert windows.closed == [10, 20, 30]


def test_player_that_just_started_is_still_proxied(windows: _Windows) -> None:
    windows.ages[10] = 4.0
    _check(_start_fleasion(windows), times=3)

    assert windows.closed == [10]
    assert windows.notices == []


def test_only_the_new_one_of_two_open_players_is_proxied(windows: _Windows) -> None:
    windows.ages |= {10: 3600.0, 20: 1.0}
    _check(_start_fleasion(windows), times=3)

    assert windows.closed == [20]
    assert len(windows.notices) == 1


def test_closing_a_player_left_alone_clears_the_cache_and_the_next_is_proxied(
    windows: _Windows,
) -> None:
    windows.ages[10] = 3600.0
    monitor = _start_fleasion(windows)
    _check(monitor, times=2)
    assert windows.cleared == []

    del windows.ages[10]
    _check(monitor, times=2)
    assert windows.cleared == [False]

    windows.ages[20] = 1.0
    _check(monitor, times=2)
    assert windows.closed == [20]


def test_a_later_launch_is_proxied_however_long_it_took_to_notice(windows: _Windows) -> None:
    monitor = _start_fleasion(windows)
    _check(monitor)

    # Such as when the check was still waiting for Studio
    windows.ages[10] = 9.0
    _check(monitor)
    assert windows.closed == [10]


def test_restarted_fleasion_keeps_its_own_player(windows: _Windows) -> None:
    windows.ages[10] = 3600.0
    windows.env_proxy_players.adopt([10])
    monitor = _start_fleasion(windows, adopts_player=True)
    _check(monitor, times=3)
    assert windows.closed == []
    assert windows.notices == []

    del windows.ages[10]
    _check(monitor)
    assert windows.cleared == [False]


@pytest.mark.parametrize(('age', 'closed'), [(1.0, [10, 20]), (30.0, [10])])
def test_second_player_is_only_proxied_soon_after_it_started(
    windows: _Windows, age: float, closed: list[int]
) -> None:
    windows.ages[10] = 1.0
    monitor = _start_fleasion(windows)
    _check(monitor, times=2)
    windows.ages[20] = age
    _check(monitor, times=3)
    assert windows.closed == closed


def test_players_opened_while_env_proxy_is_off_are_left_alone(windows: _Windows) -> None:
    monitor = _start_fleasion(windows)
    settings = monitor.app_config.settings
    settings.proxy_mode = ProxyMode.HOSTS
    monitor._proxy_master = None
    settings.proxy_features_enabled = False
    windows.ages |= {10: 1.0, 20: 1.0}
    _check(monitor, times=2)
    settings.proxy_mode = ProxyMode.ENV
    settings.proxy_features_enabled = True
    _check(monitor, times=2)
    assert windows.closed == []
    assert windows.notices == []
