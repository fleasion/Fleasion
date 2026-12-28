"""The CA guard's decision at the end of the launch window."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

import pytest

from fleasion.proxy.runtime import ca_guard
from fleasion.proxy.runtime.ca_guard import RobloxCaGuard
from fleasion.proxy.system import host_os, roblox_ca
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.proxy.system.roblox_ca import CacertInspection


@pytest.mark.parametrize('ends_healthy', [True, False])
def test_roblox_restarts_only_if_the_last_check_is_unhealthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends_healthy: bool
) -> None:
    clock = 0.0
    repairs: list[str] = []
    checks = itertools.count()

    # The bundle keeps changing, and is only right once the window is over
    def inspect(_ca_file: Path, _ca_pem: str, _reason: str) -> CacertInspection:
        window = roblox_ca.CACERT_LAUNCH_SETTLE_SECONDS + roblox_ca.CACERT_LAUNCH_POLL_SECONDS
        return {'sha256': str(next(checks)), 'healthy': ends_healthy and clock >= window}

    def sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    def discard_log(_category: str, _message: str) -> None:
        pass

    def target(_exe: Path) -> tuple[Path, str]:
        return tmp_path / 'cacert.pem', 'pem'

    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(ca_guard.time, 'sleep', sleep)
    monkeypatch.setattr(ca_guard.time, 'monotonic', lambda: clock)
    monkeypatch.setattr(roblox_ca, 'log_cacert_state', inspect)
    monkeypatch.setattr(log_buffer, 'log', discard_log)
    guard = RobloxCaGuard(lambda: False, lambda: None)
    monkeypatch.setattr(guard, 'target', target)

    def repair(_exe: Path, _pem: str, _file: Path, reason: str) -> None:
        repairs.append(reason)

    monkeypatch.setattr(guard, '_repair_and_restart', repair)
    guard.refresh_and_restart(tmp_path / 'RobloxPlayerBeta.exe')

    assert len(repairs) == (0 if ends_healthy else 1)
