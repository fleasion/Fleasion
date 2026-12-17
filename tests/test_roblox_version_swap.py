"""The Roblox monitor swaps in the pinned Player when Env Proxy does not relaunch it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.app import roblox_monitor
from fleasion.config.types import ProxyMode

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.config import ConfigManager
    from fleasion.proxy.master import ProxyMaster

_LAUNCHER_PLAYER = Path('C:/Roblox/version-live/RobloxPlayerBeta.exe')
_PINNED_PLAYER = Path('C:/Fleasion/RobloxVersions/version-pinned/RobloxPlayerBeta.exe')


class _FakeWindows:
    """Record pinned swaps and report whether one happened."""

    def __init__(self, *, swaps: bool) -> None:
        self.swaps = swaps
        self.calls: list[tuple[Path, Callable[[Path], bool] | None]] = []

    def relaunch_roblox_with_pinned_player(
        self, pinned: Path, *, prepare_launch: Callable[[Path], bool] | None = None
    ) -> bool:
        self.calls.append((pinned, prepare_launch))
        return self.swaps


def _monitor(
    monkeypatch: pytest.MonkeyPatch,
    windows: _FakeWindows,
    *,
    pinned: Path | None = _PINNED_PLAYER,
    sampled: bool = True,
) -> roblox_monitor.RobloxExitMonitor:
    config = cast(
        'ConfigManager', SimpleNamespace(proxy_mode=ProxyMode.HOSTS, proxy_features_enabled=True)
    )
    monitor = roblox_monitor.RobloxExitMonitor(config, proxy_master=None)
    monitor._player_status_sampled = sampled  # pyright: ignore[reportPrivateUsage]

    def pinned_player_exe(_config: ConfigManager) -> Path | None:
        return pinned

    monkeypatch.setattr(roblox_monitor, '_platform_windows', windows)
    monkeypatch.setattr(roblox_monitor, 'pinned_player_exe', pinned_player_exe)
    return monitor


def _swap(monitor: roblox_monitor.RobloxExitMonitor) -> Path:
    return monitor._start_pinned_player_instead(  # pyright: ignore[reportPrivateUsage]
        _LAUNCHER_PLAYER, proxy_features_enabled=True
    )


def test_a_swapped_launch_reports_the_pinned_player(monkeypatch: pytest.MonkeyPatch) -> None:
    windows = _FakeWindows(swaps=True)

    assert _swap(_monitor(monkeypatch, windows)) == _PINNED_PLAYER
    assert windows.calls == [(_PINNED_PLAYER, None)]


def test_a_launch_that_was_not_swapped_keeps_the_launcher_player(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows = _FakeWindows(swaps=False)

    assert _swap(_monitor(monkeypatch, windows)) == _LAUNCHER_PLAYER
    assert len(windows.calls) == 1


@pytest.mark.parametrize(
    'pinned, sampled',
    [(None, True), (_PINNED_PLAYER, False)],
    ids=['nothing pinned', 'running before Fleasion started'],
)
def test_the_player_is_left_alone_without_a_pin_or_before_the_first_status_check(
    monkeypatch: pytest.MonkeyPatch, pinned: Path | None, *, sampled: bool
) -> None:
    windows = _FakeWindows(swaps=True)

    assert _swap(_monitor(monkeypatch, windows, pinned=pinned, sampled=sampled)) == (
        _LAUNCHER_PLAYER
    )
    assert windows.calls == []


def test_the_pinned_player_gets_fleasions_ca_before_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows = _FakeWindows(swaps=True)
    ensured: list[Path] = []

    def ensure(path: Path, *, settle: bool) -> dict[str, bool]:
        assert not settle
        ensured.append(path)
        return {'success': True}

    monitor = _monitor(monkeypatch, windows)
    monitor._proxy_master = cast(  # pyright: ignore[reportPrivateUsage]
        'ProxyMaster', SimpleNamespace(ca_guard=SimpleNamespace(ensure=ensure))
    )
    _swap(monitor)

    prepare_launch = windows.calls[0][1]
    assert prepare_launch is not None
    assert prepare_launch(_PINNED_PLAYER)
    assert ensured == [_PINNED_PLAYER]
