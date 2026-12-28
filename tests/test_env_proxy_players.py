"""Env Proxy remembers which Players it started and which it leaves alone."""

from __future__ import annotations

from pathlib import Path

import pytest

from fleasion.utils.windows.env_proxy_players import EnvProxyPlayers, PlayerProcesses

EXE = Path('RobloxPlayerBeta.exe')
PACKAGE_EXE = Path('WindowsApps/RobloxPlayerBeta.exe')


class _Processes:
    """The Players a fake PC is running, by PID, with the PID that started each."""

    def __init__(self) -> None:
        self.parents: dict[int, int] = {}
        self.exes: dict[int, Path] = {}
        self.players = EnvProxyPlayers(
            PlayerProcesses(
                running_pids=self.running_pids,
                is_running=self.parents.__contains__,
                parent_pid=self.parents.get,
                exe_path=self.exe_path,
                is_package_exe=PACKAGE_EXE.__eq__,
            )
        )

    def running_pids(self) -> list[int]:
        return list(self.parents)

    def exe_path(self, pid: int) -> Path:
        return self.exes.get(pid, EXE)

    def relaunch(self, old_pid: int, pid: int) -> None:
        del self.parents[old_pid]
        self.parents[pid] = 1
        self.players.record_relaunch(old_pid, pid, str(EXE))


@pytest.fixture
def pc() -> _Processes:
    return _Processes()


def test_only_players_nothing_was_decided_about_are_new(pc: _Processes) -> None:
    pc.parents |= {10: 1, 20: 1, 30: 1, 40: 1}
    pc.exes[40] = PACKAGE_EXE
    pc.players.leave({20})
    pc.relaunch(30, 31)
    pc.parents[32] = 31
    assert pc.players.find_new() == {10}
    assert all(pc.players.is_handled(pid) for pid in (20, 31, 32, 40))

    pc.players.forget_handled()
    assert pc.players.find_new() == {10, 20, 31, 32}


def test_pid_of_a_closed_player_can_be_new_again(pc: _Processes) -> None:
    pc.parents[10] = 1
    pc.relaunch(10, 11)
    pc.parents[10] = 1
    assert pc.players.find_new() == {10}
    del pc.parents[11]
    assert pc.players.find_new() == {10}
    pc.parents[11] = 1
    assert pc.players.find_new() == {10, 11}
    assert not pc.players.was_started(11)


def test_player_relaunched_while_the_players_are_listed_is_remembered(pc: _Processes) -> None:
    def list_then_relaunch() -> list[int]:
        pids = pc.running_pids()
        pc.relaunch(10, 11)
        return pids

    pc.parents[10] = 1
    pc.players = EnvProxyPlayers(
        PlayerProcesses(
            running_pids=list_then_relaunch,
            is_running=pc.parents.__contains__,
            parent_pid=pc.parents.get,
            exe_path=pc.exe_path,
            is_package_exe=PACKAGE_EXE.__eq__,
        )
    )
    pc.players.find_new()
    assert pc.players.was_started(11)
    assert pc.players.is_handled(11)


def test_ownership_moves_to_another_started_player(pc: _Processes) -> None:
    pc.parents |= {10: 1, 20: 1, 30: 1}
    pc.relaunch(10, 11)
    pc.relaunch(20, 21)
    assert pc.players.running_owned() == (21, str(EXE))
    del pc.parents[21]
    assert pc.players.running_owned() == (11, str(EXE))
    del pc.parents[11]
    assert pc.players.running_owned() is None
    assert pc.players.running_started() == []


def test_adopting_takes_over_only_running_players(pc: _Processes) -> None:
    pc.parents |= {11: 1, 21: 1}
    pc.players.adopt([11, 21, 999])
    assert pc.players.running_started() == [11, 21]
    assert pc.players.running_owned() == (21, str(EXE))
    assert pc.players.find_new() == set()


def test_children_of_replaced_player_survive_the_next_scan(pc: _Processes) -> None:
    pc.parents[11188] = 1
    pc.relaunch(11188, 50001)
    pc.parents |= {13772: 11188, 1100: 11188, 99: 13772, 77: 1}
    assert pc.players.find_new() == {77}
    assert pc.players.find_new() == {77}
    assert pc.players.running_started() == [50001]


def test_retired_parent_expires_after_one_snapshot(pc: _Processes) -> None:
    pc.parents[10] = 1
    pc.relaunch(10, 11)
    assert not pc.players.find_new()
    pc.parents[20] = 10
    assert pc.players.find_new() == {20}


def test_reused_retired_pid_does_not_hide_a_new_launch(pc: _Processes) -> None:
    pc.parents[10] = 1
    pc.relaunch(10, 11)
    pc.parents |= {10: 1, 20: 10}
    assert pc.players.find_new() == {10, 20}


def test_survivors_include_grandchildren_but_not_independent_players(pc: _Processes) -> None:
    pc.parents |= {20: 10, 5: 20, 30: 1, 31: 30}
    assert pc.players.surviving_children({10}) == {20, 5}
    del pc.parents[20]
    assert pc.players.surviving_children({10, 20}) == {5}
    del pc.parents[5]
    assert not pc.players.surviving_children({10, 20, 5})
