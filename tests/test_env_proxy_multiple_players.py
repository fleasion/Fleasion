"""Every Player goes through Env Proxy once, without disturbing the others."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

if sys.platform != 'win32':
    pytest.skip('Env Proxy relaunches Players on Windows', allow_module_level=True)

from fleasion.app import roblox_monitor
from fleasion.app.roblox_monitor import RobloxExitMonitor
from fleasion.config.settings import Settings
from fleasion.config.types import ProxyMode
from fleasion.utils.windows import desktop
from fleasion.utils.windows.env_proxy_players import EnvProxyPlayers, PlayerProcesses

if TYPE_CHECKING:
    import subprocess
    import threading
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.config.app_config import AppConfig
    from fleasion.proxy.runtime.env_lifecycle import EnvProxyLifecycleController

URL = 'http://127.0.0.1:58443'


class _Windows:
    """The Players running on a fake PC, by PID, with the PID that started each."""

    def __init__(self, exe: Path) -> None:
        self.exe = exe
        self.players: dict[int, int] = {}
        self.closed: list[int] = []

        # Players that have been open for a while, by age in seconds
        self.ages: dict[int, float] = {}
        self._next_pid = 1000

    def close(self, pid: int, *_args: object, **_kwargs: object) -> bool:
        self.closed.append(pid)
        return self.players.pop(pid, None) is not None

    def spawn(self, _args: list[str], **_kwargs: object) -> SimpleNamespace:
        self._next_pid += 1
        self.players[self._next_pid] = 1
        return SimpleNamespace(pid=self._next_pid)

    def new_fleasion(self) -> EnvProxyPlayers:
        """What Env Proxy knows in a process that has just started."""
        return EnvProxyPlayers(
            PlayerProcesses(
                running_pids=lambda: self.pids(''),
                is_running=lambda pid: self.is_running(pid, ''),
                parent_pid=self.parent,
                exe_path=self.exe_path,
                is_package_exe=lambda _exe_path: False,
            )
        )

    def processes(self) -> list[dict[str, object]]:
        return [
            {
                'ProcessId': pid,
                'ExecutablePath': str(self.exe),
                'CommandLine': f'"{self.exe}" roblox-player:1+launchmode:play+gameinfo:{pid}',
            }
            for pid in self.players
        ]


    def pids(self, _name: str) -> list[int]:
        return list(self.players)

    def first_pid(self, _name: str) -> int | None:
        return next(iter(self.players), None)

    def is_running(self, pid: int, _name: str) -> bool:
        return pid in self.players

    def parent(self, pid: int) -> int | None:
        return self.players.get(pid)

    def age(self, pid: int) -> float:
        return self.ages.get(pid, 0.0)

    def exe_path(self, _pid: int) -> Path:
        return self.exe

    def has_exited(self, pid: int, *_args: object) -> bool:
        return pid not in self.players


def _nothing(*_args: object) -> None:
    return None


def _no_environment(_url: str) -> dict[str, str]:
    return {}


def _elevation(value: bool | None) -> Callable[[int], bool | None]:
    def read(_pid: int) -> bool | None:
        return value

    return read


@pytest.fixture
def windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Windows:
    exe = tmp_path / 'RobloxPlayerBeta.exe'
    exe.touch()
    pc = _Windows(exe)
    monkeypatch.setattr(desktop.player_elevation, 'player_elevated', _elevation(False))
    monkeypatch.setattr(desktop, '_is_process_elevated', lambda: False)
    fakes: dict[str, object] = {
        'env_proxy_players': pc.new_fleasion(),
        '_find_pids': pc.pids,
        '_find_pid': pc.first_pid,
        '_pid_is_running': pc.is_running,
        '_query_exe_path': pc.exe_path,
        'player_age_seconds': pc.age,
        '_query_roblox_player_processes': pc.processes,
        '_capture_bloxstrap_watcher_handoff': _nothing,
        '_force_close_process_immediately': pc.close,
        '_request_process_window_close': pc.close,
        '_wait_for_pid_exit': pc.has_exited,
        '_spawn_windows_process': pc.spawn,
        '_observe_player_start': _nothing,
        '_proxy_environment': _no_environment,
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(desktop, name, fake)
    return pc


class _Lifecycle:
    owns_player = False
    operation_in_progress = False

    def handle_player_launch(self, _exe_path: Path | None) -> bool:
        return desktop.relaunch_roblox_with_proxy_env(URL)


class _Monitor(RobloxExitMonitor):
    def __init__(self, settings: Settings) -> None:
        self.lifecycle = _Lifecycle()
        super().__init__(
            cast('AppConfig', SimpleNamespace(settings=settings)),
            env_lifecycle=cast('EnvProxyLifecycleController', self.lifecycle),
        )

    def tick(self) -> None:
        self._handle_additional_windows_player()


def _run_now(function: Callable[..., object]) -> Callable[..., object]:
    return function


@pytest.fixture
def settings() -> Settings:
    settings = Settings()
    settings.proxy_mode = ProxyMode.ENV
    settings.proxy_features_enabled = True
    return settings


@pytest.fixture
def monitor(
    windows: _Windows, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> _Monitor:
    """A monitor whose launch work runs at once instead of in a thread."""

    def player_exe() -> Path:
        return windows.exe

    monkeypatch.setattr(roblox_monitor, 'run_in_thread', _run_now)
    monkeypatch.setattr(roblox_monitor, '_platform_windows', desktop)
    monkeypatch.setattr(roblox_monitor, 'get_roblox_player_exe_path', player_exe)
    monkeypatch.setattr(roblox_monitor, 'is_roblox_running', lambda: bool(windows.players))
    return _Monitor(settings)


def test_second_player_is_proxied_and_the_first_is_left_alone(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players[10] = 1
    monitor.tick()
    assert list(windows.players) == [1001]
    windows.players[20] = 1
    monitor.tick()
    monitor.tick()
    assert windows.closed == [10, 20]
    assert list(windows.players) == [1001, 1002]


def test_two_players_started_together_are_both_proxied(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    monitor.tick()
    monitor.tick()
    monitor.tick()
    assert windows.closed == [10, 20]
    assert list(windows.players) == [1001, 1002]


def test_player_started_by_a_proxied_one_is_left_alone(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players[10] = 1
    monitor.tick()
    windows.players.clear()
    windows.players[30] = 1001
    monitor.tick()
    monitor.tick()
    assert list(windows.players) == [30]


def test_failed_relaunch_is_not_repeated(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[int] = []

    def refuse(pid: int, *_args: object, **_kwargs: object) -> bool:
        attempts.append(pid)
        return False

    monkeypatch.setattr(desktop, '_force_close_process_immediately', refuse)
    windows.players[10] = 1
    monitor.tick()
    monitor.tick()
    assert attempts == [10]


def test_failed_relaunch_does_not_give_up_on_another_player(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_first(pid: int, *_args: object, **_kwargs: object) -> bool:
        return pid != 10 and windows.close(pid)

    monkeypatch.setattr(desktop, '_force_close_process_immediately', refuse_first)
    windows.players |= {10: 1, 20: 1}
    for _ in range(3):
        monitor.tick()
    assert list(windows.players) == [10, 1001]


def test_launch_that_fails_before_any_player_is_not_repeated(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[Path | None] = []

    def not_ready(exe_path: Path | None) -> bool:
        attempts.append(exe_path)
        return False

    monkeypatch.setattr(monitor.lifecycle, 'handle_player_launch', not_ready)
    windows.players |= {10: 1, 20: 1}
    monitor.tick()
    monitor.tick()
    assert len(attempts) == 1


def test_reused_pid_counts_as_a_new_player(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players[10] = 1
    desktop.env_proxy_players.leave({10})
    monitor.tick()
    del windows.players[10]
    monitor.tick()
    windows.players[10] = 1
    monitor.tick()
    assert windows.closed == [10]


@pytest.mark.parametrize(
    ('mode', 'features'), [(ProxyMode.HOSTS, True), (ProxyMode.ENV, False)]
)
def test_turning_env_proxy_on_restarts_running_players_only_when_asked(
    windows: _Windows, monitor: _Monitor, settings: Settings, mode: ProxyMode, features: bool
) -> None:
    settings.proxy_mode = mode
    settings.proxy_features_enabled = features
    windows.players |= {10: 1, 20: 1}
    monitor.tick()
    settings.proxy_mode = ProxyMode.ENV
    settings.proxy_features_enabled = True
    monitor.tick()
    assert windows.closed == []

    # Settings and the tray ask for it, as they tell the user they will
    monitor.relaunch_running_players().join()
    monitor.tick()
    assert windows.closed == [10, 20]
    assert list(windows.players) == [1001, 1002]


def test_starting_fleasion_leaves_a_second_player_in_its_game(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    windows.ages |= {10: 600.0, 20: 600.0}
    monitor._proxy_new_windows_players(windows.exe)  # pyright: ignore[reportPrivateUsage]
    monitor.tick()
    monitor.tick()
    assert windows.closed == [10]


@pytest.mark.parametrize(('waited', 'closed'), [(1.0, [10]), (30.0, [])])
def test_player_that_waited_for_another_launch_is_only_relaunched_soon_after(
    windows: _Windows,
    monitor: _Monitor,
    waited: float,
    closed: list[int],
) -> None:
    monitor.lifecycle.operation_in_progress = True
    windows.players[10] = 1
    monitor.tick()
    windows.ages[10] = waited
    monitor.lifecycle.operation_in_progress = False
    monitor.tick()
    monitor.tick()
    assert windows.closed == closed


def test_repair_relaunches_the_monitored_player(
    windows: _Windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.players |= {10: 1, 20: 1}
    desktop.env_proxy_players.owned = (20, str(windows.exe))
    assert desktop.relaunch_roblox_with_proxy_env(URL, force=True)
    assert windows.closed == [20]


def test_exit_closes_every_player_the_proxy_started(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    monitor.tick()
    monitor.tick()
    windows.players[30] = 1
    desktop.close_other_env_proxy_players()
    assert list(windows.players) == [1002, 30]
    assert desktop.close_roblox_for_env_lifecycle()
    assert list(windows.players) == [30]


def test_next_fleasion_closes_the_players_it_adopted(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.players |= {10: 1, 20: 1}
    monitor.tick()
    monitor.tick()
    pids = desktop.env_proxy_players.running_started()
    assert pids == [1001, 1002]

    # The next process knows only what its arguments tell it
    monkeypatch.setattr(desktop, 'env_proxy_players', windows.new_fleasion())
    windows.players[30] = 1
    desktop.env_proxy_players.adopt([*pids, 999])
    assert desktop.env_proxy_players.find_new() == {30}
    desktop.close_other_env_proxy_players()
    assert desktop.close_roblox_for_env_lifecycle()
    assert list(windows.players) == [30]


def test_age_of_this_process_is_read() -> None:
    assert 0 <= desktop.player_age_seconds(os.getpid()) < 3600


def test_closing_the_owned_player_leaves_the_others_open(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    monitor.tick()
    monitor.tick()
    assert desktop.close_roblox_for_env_lifecycle()
    assert list(windows.players) == [1001]


def test_ownership_moves_to_a_proxied_player_that_is_still_running(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    monitor.tick()
    monitor.tick()
    assert desktop.get_roblox_process_identity() == (1002, str(windows.exe))
    del windows.players[1002]
    assert desktop.get_roblox_process_identity() == (1001, str(windows.exe))
    assert desktop.env_proxy_players.was_started(1001)
    assert not desktop.env_proxy_players.was_started(1002)


def test_children_created_during_relaunch_are_not_restarted(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    def close_with_children(pid: int, *_args: object, **_kwargs: object) -> bool:
        if pid == 11188:
            windows.players |= {13772: pid, 1100: pid}
        return windows.close(pid)

    monkeypatch.setattr(desktop, '_force_close_process_immediately', close_with_children)
    windows.players[11188] = 1
    for _ in range(4):
        monitor.tick()
    assert windows.closed == [11188]
    assert windows.players == {13772: 11188, 1100: 11188, 1001: 1}


def test_lower_child_pid_does_not_win_over_parent(
    windows: _Windows, monitor: _Monitor
) -> None:
    windows.players |= {1100: 11188, 11188: 1}
    monitor.tick()
    monitor.tick()
    assert windows.closed == [11188]


def test_selected_player_disappears_during_preparation(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.players[10] = 1
    monitor.tick()
    windows.players[20] = 1

    def replace_before_query() -> list[dict[str, object]]:
        del windows.players[20]
        windows.players[30] = 1001
        return windows.processes()

    monkeypatch.setattr(desktop, '_query_roblox_player_processes', replace_before_query)
    monitor.tick()
    monitor.tick()
    assert windows.closed == [10]
    assert windows.players == {1001: 1, 30: 1001}


def test_deeplink_retry_waits_for_actual_successor(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.players[10] = 1
    queries = 0

    def query() -> list[dict[str, object]]:
        nonlocal queries
        queries += 1
        if queries == 2:
            windows.players[20] = 1
        if queries == 3:
            windows.players[30] = 10
        return windows.processes()

    def close(pid: int, *_args: object, **_kwargs: object) -> bool:
        if pid == 10:
            del windows.players[pid]
            return False
        return windows.close(pid)

    monkeypatch.setattr(desktop, '_query_roblox_player_processes', query)
    monkeypatch.setattr(desktop, '_force_close_process_immediately', close)
    monitor.tick()
    assert windows.closed == [30]
    assert windows.players == {20: 1, 1001: 1}
    monitor.tick()
    assert windows.closed == [30, 20]


def test_plain_relaunch_stops_when_a_successor_survives(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.players[10] = 1

    def plain_processes() -> list[dict[str, object]]:
        return [dict(proc, CommandLine='') for proc in windows.processes()]

    def finish(pid: int, *_args: object, **_kwargs: object) -> bool:
        windows.close(pid)
        windows.players[20] = pid
        return False

    wait = desktop._wait_for_player_family_exit  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(desktop, '_query_roblox_player_processes', plain_processes)
    monkeypatch.setattr(desktop, '_force_close_process_immediately', finish)

    def no_wait(pid: int, cancel: threading.Event | None) -> bool:
        return wait(pid, cancel, timeout=0)

    monkeypatch.setattr(desktop, '_wait_for_player_family_exit', no_wait)
    monitor.tick()
    monitor.tick()
    assert windows.closed == [10]
    assert windows.players == {20: 10}
    assert desktop.env_proxy_players.running_owned() is None


def test_plain_relaunch_waits_only_for_related_players(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.players[10] = 1

    def plain_processes() -> list[dict[str, object]]:
        return [dict(proc, CommandLine='') for proc in windows.processes()]

    def close(pid: int, *_args: object, **_kwargs: object) -> bool:
        windows.players.update({20: pid, 30: 1})
        return windows.close(pid)

    def settle(_seconds: float) -> None:
        del windows.players[20]

    monkeypatch.setattr(desktop, '_query_roblox_player_processes', plain_processes)
    monkeypatch.setattr(desktop, '_force_close_process_immediately', close)
    monkeypatch.setattr(desktop, 'time', SimpleNamespace(monotonic=lambda: 0.0, sleep=settle))
    monitor.tick()
    assert windows.closed == [10]
    assert windows.players == {30: 1, 1001: 1}


def test_replacement_reports_early_exit_and_window_state(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    times = iter([0.0, 0.1, 1.65, 10.0, 10.1, 15.1])
    monkeypatch.setattr(desktop, 'time', SimpleNamespace(monotonic=lambda: next(times)))

    def record(_tag: str, text: str) -> None:
        messages.append(text)

    def visible(_timeout: float, *, pid: int, **_kwargs: object) -> bool:
        return pid == 42

    monkeypatch.setattr(desktop, 'log_buffer', SimpleNamespace(log=record))
    monkeypatch.setattr(desktop, 'wait_for_roblox_window', visible)
    observe = desktop._observe_player_start  # pyright: ignore[reportPrivateUsage]
    codes = iter([None, -1])
    observe(cast('subprocess.Popen[bytes]', SimpleNamespace(pid=41, poll=lambda: next(codes))), None, URL)
    observe(cast('subprocess.Popen[bytes]', SimpleNamespace(pid=42, poll=lambda: None)), None, URL)
    assert 'PID 41 exited with code 0xFFFFFFFF after 1.65s' in messages[0]
    assert 'visible window observed=False' in messages[0]
    assert 'PID 42 still running after 5.10s' in messages[1]
    assert 'visible window observed=True' in messages[1]


def test_elevated_player_is_left_open_and_warned_once(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.players[10] = 1
    monkeypatch.setattr(desktop.player_elevation, 'player_elevated', _elevation(True))
    monitor.tick()
    monitor.tick()
    assert windows.closed == []
    assert windows.players == {10: 1}
    assert desktop.player_elevation.take_warning() == (windows.exe, False)
    assert desktop.player_elevation.take_warning() is None


def test_elevation_required_after_unknown_token(
    windows: _Windows, monitor: _Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError(0, 'Elevation required', None, 740)

    windows.players[10] = 1
    monkeypatch.setattr(desktop.player_elevation, 'player_elevated', _elevation(None))
    monkeypatch.setattr(desktop, '_spawn_windows_process', refuse)
    monitor.tick()
    assert windows.closed == [10]
    assert desktop.player_elevation.take_warning() == (windows.exe, True)


def test_hidden_player_diagnostics_only_for_stall_or_fast_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks: list[int] = []
    times = iter([0.0, 5.1, 10.0, 13.5, 20.0, 20.5])

    def check(url: str, pid: int, _cancel: threading.Event | None) -> None:
        assert url == URL
        checks.append(pid)

    monkeypatch.setattr(desktop, 'time', SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(desktop, 'diagnose_env_launch', check)
    observe = desktop._observe_player_start  # pyright: ignore[reportPrivateUsage]
    codes = iter([None, 0xC0000409, 0])
    for pid in (41, 42, 43):
        child = cast('subprocess.Popen[bytes]', SimpleNamespace(pid=pid, poll=lambda: next(codes)))
        observe(child, None, URL)
    assert checks == [41, 42]
