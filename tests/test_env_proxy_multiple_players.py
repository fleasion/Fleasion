"""Every Player goes through Env Proxy once, without disturbing the others."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from fleasion.app import roblox_monitor
from fleasion.app.roblox_monitor import RobloxExitMonitor
from fleasion.config.types import ProxyMode
from fleasion.utils.windows import desktop

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

URL = 'http://127.0.0.1:58443'


class _Windows:
    """The Players running on a fake PC, by PID, with the PID that started each."""

    def __init__(self, exe: Path) -> None:
        self.exe = exe
        self.players: dict[int, int] = {}
        self.closed: list[int] = []
        self._next_pid = 1000

    def close(self, pid: int, *_args: object, **_kwargs: object) -> bool:
        self.closed.append(pid)
        return self.players.pop(pid, None) is not None

    def spawn(self, _args: list[str], **_kwargs: object) -> SimpleNamespace:
        self._next_pid += 1
        self.players[self._next_pid] = 1
        return SimpleNamespace(pid=self._next_pid)

    def processes(self) -> list[dict[str, object]]:
        return [
            {
                'ProcessId': pid,
                'ExecutablePath': str(self.exe),
                'CommandLine': f'"{self.exe}" roblox-player:1+launchmode:play+gameinfo:{pid}',
            }
            for pid in self.players
        ]


@pytest.fixture
def windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Windows:
    exe = tmp_path / 'RobloxPlayerBeta.exe'
    exe.touch()
    pc = _Windows(exe)
    fakes: dict[str, object] = {
        '_env_proxy_owned_process': None,
        '_env_proxy_started': {},
        '_env_proxy_handled_pids': set(),
        '_env_proxy_relaunches': {},
        '_find_pids': lambda _name: list(pc.players),
        '_find_pid': lambda _name: next(iter(pc.players), None),
        '_pid_is_running': lambda pid, _name: pid in pc.players,
        '_parent_pid_of_process': pc.players.get,
        '_query_exe_path': lambda _pid: exe,
        '_query_roblox_player_processes': pc.processes,
        '_capture_bloxstrap_watcher_handoff': lambda _pid: None,
        '_force_close_process_immediately': pc.close,
        '_request_process_window_close': pc.close,
        '_wait_for_pid_exit': lambda pid, *_args: pid not in pc.players,
        '_spawn_windows_process': pc.spawn,
        '_proxy_environment': lambda _url: {},
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(desktop, name, fake)
    return pc


@pytest.fixture
def monitor(windows: _Windows, monkeypatch: pytest.MonkeyPatch) -> RobloxExitMonitor:
    """A monitor whose launch work runs at once instead of in a thread."""

    def run_now(function: Callable[..., object]) -> Callable[..., None]:
        def call(*args: object) -> None:
            function(*args)

        return call

    lifecycle = SimpleNamespace(
        owns_player=False,
        operation_in_progress=False,
        handle_player_launch=lambda _exe: desktop.relaunch_roblox_with_proxy_env(URL),
    )
    settings = SimpleNamespace(proxy_mode=ProxyMode.ENV, proxy_features_enabled=True)
    fake = SimpleNamespace(
        app_config=SimpleNamespace(settings=settings), env_lifecycle=lifecycle, _new_players={}
    )
    fake._proxy_new_windows_players = lambda exe: RobloxExitMonitor._proxy_new_windows_players(
        fake, exe
    )
    monkeypatch.setattr(roblox_monitor, 'run_in_thread', run_now)
    monkeypatch.setattr(roblox_monitor, '_platform_windows', desktop)
    monkeypatch.setattr(roblox_monitor, 'get_roblox_player_exe_path', lambda: windows.exe)
    return fake


def _tick(monitor: RobloxExitMonitor) -> None:
    RobloxExitMonitor._handle_additional_windows_player(monitor)


def test_second_player_is_proxied_and_the_first_is_left_alone(
    windows: _Windows, monitor: RobloxExitMonitor
) -> None:
    windows.players[10] = 1
    _tick(monitor)
    assert list(windows.players) == [1001]
    windows.players[20] = 1
    _tick(monitor)
    _tick(monitor)
    assert windows.closed == [10, 20]
    assert list(windows.players) == [1001, 1002]


def test_two_players_started_together_are_both_proxied(
    windows: _Windows, monitor: RobloxExitMonitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    _tick(monitor)
    _tick(monitor)
    _tick(monitor)
    assert windows.closed == [10, 20]
    assert list(windows.players) == [1001, 1002]


def test_player_started_by_a_proxied_one_is_left_alone(
    windows: _Windows, monitor: RobloxExitMonitor
) -> None:
    windows.players[10] = 1
    _tick(monitor)
    windows.players.clear()
    windows.players[30] = 1001
    _tick(monitor)
    _tick(monitor)
    assert list(windows.players) == [30]


def test_failed_relaunch_is_not_repeated(
    windows: _Windows, monitor: RobloxExitMonitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[int] = []
    monkeypatch.setattr(
        desktop, '_force_close_process_immediately', lambda pid, *_a, **_k: attempts.append(pid)
    )
    windows.players[10] = 1
    _tick(monitor)
    _tick(monitor)
    assert attempts == [10]


def test_reused_pid_counts_as_a_new_player(
    windows: _Windows, monitor: RobloxExitMonitor
) -> None:
    windows.players[10] = 1
    desktop.mark_env_proxy_players_handled({10})
    _tick(monitor)
    del windows.players[10]
    _tick(monitor)
    windows.players[10] = 1
    _tick(monitor)
    assert windows.closed == [10]


@pytest.mark.parametrize(
    'setting', [{'proxy_mode': ProxyMode.HOSTS}, {'proxy_features_enabled': False}]
)
def test_turning_env_proxy_on_does_not_restart_a_running_player(
    windows: _Windows, monitor: RobloxExitMonitor, setting: dict[str, object]
) -> None:
    settings = monitor.app_config.settings
    before = vars(settings).copy()
    vars(settings).update(setting)
    windows.players[10] = 1
    _tick(monitor)
    vars(settings).update(before)
    _tick(monitor)
    assert windows.closed == []


@pytest.mark.parametrize(('waited', 'closed'), [(1.0, [10]), (30.0, [])])
def test_player_that_waited_for_another_launch_is_only_relaunched_soon_after(
    windows: _Windows,
    monitor: RobloxExitMonitor,
    monkeypatch: pytest.MonkeyPatch,
    waited: float,
    closed: list[int],
) -> None:
    now = 100.0
    monkeypatch.setattr(roblox_monitor.time, 'monotonic', lambda: now)
    monitor.env_lifecycle.operation_in_progress = True
    windows.players[10] = 1
    _tick(monitor)
    now += waited
    monitor.env_lifecycle.operation_in_progress = False
    _tick(monitor)
    _tick(monitor)
    assert windows.closed == closed


def test_repair_relaunches_the_monitored_player(windows: _Windows) -> None:
    windows.players |= {10: 1, 20: 1}
    desktop._env_proxy_owned_process = (20, str(windows.exe))
    assert desktop.relaunch_roblox_with_proxy_env(URL, force=True)
    assert windows.closed == [20]


def test_exit_closes_every_player_the_proxy_started(
    windows: _Windows, monitor: RobloxExitMonitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    _tick(monitor)
    _tick(monitor)
    windows.players[30] = 1
    desktop.close_other_env_proxy_players()
    assert list(windows.players) == [1002, 30]
    assert desktop.close_roblox_for_env_lifecycle()
    assert list(windows.players) == [30]


def test_closing_the_owned_player_leaves_the_others_open(
    windows: _Windows, monitor: RobloxExitMonitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    _tick(monitor)
    _tick(monitor)
    assert desktop.close_roblox_for_env_lifecycle()
    assert list(windows.players) == [1001]


def test_ownership_moves_to_a_proxied_player_that_is_still_running(
    windows: _Windows, monitor: RobloxExitMonitor
) -> None:
    windows.players |= {10: 1, 20: 1}
    _tick(monitor)
    _tick(monitor)
    assert desktop.get_roblox_process_identity() == (1002, str(windows.exe))
    del windows.players[1002]
    assert desktop.get_roblox_process_identity() == (1001, str(windows.exe))
    assert desktop.is_env_proxy_started_player(1001)
    assert not desktop.is_env_proxy_started_player(1002)
