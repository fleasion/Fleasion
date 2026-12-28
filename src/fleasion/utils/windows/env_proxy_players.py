"""Which Roblox Players Env Proxy started, owns or leaves alone on Windows."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path


# The shared lifecycle invokes the Windows launcher synchronously on the monitor worker
# Scope the selection to that call so concurrent repairs and other launches cannot inherit it
monitor_player_pid = ContextVar[int | None]('monitor_player_pid', default=None)


@dataclass(frozen=True, slots=True)
class PlayerProcesses:
    """How to look at the Players that Windows is running."""

    running_pids: Callable[[], Iterable[int]]
    is_running: Callable[[int], bool]
    parent_pid: Callable[[int], int | None]
    exe_path: Callable[[int], Path | None]
    is_package_exe: Callable[[Path | None], bool]


class EnvProxyPlayers:
    """The Players Env Proxy has dealt with, by PID.

    Every Player is relaunched through the proxy at most once. One of those it
    started is owned: its CA is monitored, and it stands for the Player when
    Fleasion exits or restarts.
    """

    def __init__(self, processes: PlayerProcesses) -> None:
        self._processes = processes

        # The PID and executable of the owned Player, which may have closed since
        self.owned: tuple[int, str] | None = None

        # The executable of each Player that Env Proxy started
        self._started: dict[int, str] = {}

        # Players Env Proxy started, tried to relaunch or has decided to leave as they are
        self._handled: set[int] = set()

        # A terminated Player may have created children since the last snapshot
        self._retired_parents: set[int] = set()

    #
    # Looking up
    #

    def running_owned(self) -> tuple[int, str] | None:
        """Return the owned Player, or another one Env Proxy started once it has closed."""
        if self.owned is None:
            return None
        owned_pid, _ = self.owned
        if self._processes.is_running(owned_pid):
            return self.owned

        # A crashed relaunch must not poison the next real launch
        self._started.pop(owned_pid, None)
        self.owned = next(
            (
                (pid, exe_path)
                for pid, exe_path in list(self._started.items())
                if self._processes.is_running(pid)
            ),
            None,
        )
        return self.owned

    def running_started(self) -> list[int]:
        """Return the running Players that Env Proxy started."""
        return [pid for pid in list(self._started) if self._processes.is_running(pid)]

    def was_started(self, pid: object) -> bool:
        """Return whether Env Proxy started this Player."""
        return pid in self._started

    def parent_pid(self, pid: int) -> int | None:
        """Return the creator of a Player, if still observable."""
        try:
            return self._processes.parent_pid(pid)
        except AttributeError, OSError:
            return None

    def is_handled(self, pid: int) -> bool:
        """Return whether Env Proxy is done with this Player."""
        return pid in self._handled

    def surviving_children(self, roots: set[int]) -> set[int]:
        """Find live Player descendants of a launch that has just exited."""
        running = set(self._processes.running_pids())
        parents = {pid: self.parent_pid(pid) for pid in running - roots}
        family = roots.copy()
        while children := {pid for pid, parent in parents.items() if parent in family} - family:
            family.update(children)
        return {pid for pid in family & running if self._processes.is_running(pid)}

    def find_new(self) -> set[int]:
        """Return running Players that Env Proxy has not dealt with yet.

        Follow observed parent chains independently of PID enumeration order.
        A retired PID identifies a parent for one snapshot only, never a live target.
        """
        known = self._handled | self._started.keys()
        retired = self._retired_parents.copy()
        running = set(self._processes.running_pids())
        parents = {pid: self.parent_pid(pid) for pid in running - self._handled}
        handled = self._handled | (retired - running)
        for pid in parents:
            if self._processes.is_package_exe(self._processes.exe_path(pid)):
                handled.add(pid)

        # Resolve grandchildren too, even if they were listed before their parents
        while children := {pid for pid, parent in parents.items() if parent in handled} - handled:
            handled.update(children)
        self._handled.update(running & handled)
        self._retired_parents.difference_update(retired)
        new = running - self._handled

        # Windows reuses the PIDs of closed Players
        for pid in known - running:
            self._handled.discard(pid)
            self._started.pop(pid, None)
        return new

    #
    # Recording
    #

    def leave(self, pids: Iterable[int]) -> None:
        """Leave these Players as they are, such as ones that could not be relaunched."""
        self._handled.update(pids)

    def forget_handled(self) -> None:
        """Let every running Player be relaunched, even ones that were left as they are."""
        self._handled.clear()
        self._retired_parents.clear()

    def record_relaunch(self, old_pid: int, pid: int, exe_path: str) -> None:
        """Own the Player that was started in place of another."""
        self._add_started(pid, exe_path)

        # Its PID is free again, so another Player may get it
        if old_pid != pid:
            self._retired_parents.add(old_pid)
            self._handled.discard(old_pid)

    def adopt(self, pids: Iterable[int]) -> None:
        """Take over the Players that the Fleasion before this one started."""
        for pid in pids:
            exe_path = self._processes.exe_path(pid) if self._processes.is_running(pid) else None
            if exe_path is not None:
                self._add_started(pid, str(exe_path))

    def _add_started(self, pid: int, exe_path: str) -> None:
        self.owned = (pid, exe_path)
        self._started[pid] = exe_path
        self._handled.add(pid)
