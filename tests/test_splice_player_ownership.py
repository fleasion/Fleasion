"""Each connection's keys come from the Player that opened it, not the largest one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from libfleasion.keyscan import Secrets, StopToken

from fleasion.proxy.system import host_os
from fleasion.proxy.transport import splice_keys
from fleasion.proxy.transport.splice_keys import KeyProvider

if TYPE_CHECKING:
    from collections.abc import Sequence

IN_GAME, JOINING = 100, 200
FIRST, SECOND = b'\x01' * 32, b'\x02' * 32


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, list[bytes]]]:
    """Two running Players, the one already in a game being the largest."""
    seen: list[tuple[int, list[bytes]]] = []

    def scan(pid: int, *, client_random: Sequence[bytes], **_: object) -> dict[bytes, Secrets]:
        seen.append((pid, list(client_random)))
        return {}

    monkeypatch.setattr(host_os, 'IS_LINUX', False)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(splice_keys, 'find_windows_player_pid', lambda: IN_GAME)
    monkeypatch.setattr(
        splice_keys, 'find_windows_player_ports', lambda: {5001: IN_GAME, 5002: JOINING}
    )
    monkeypatch.setattr(splice_keys, 'scan_windows', scan)
    return seen


def _read(keys: KeyProvider, *randoms: bytes) -> None:
    keys._read(randoms, StopToken(), resident_only=True)  # pyright: ignore[reportPrivateUsage]


def test_each_connection_is_looked_up_in_its_own_player(
    scans: list[tuple[int, list[bytes]]],
) -> None:
    keys = KeyProvider()
    keys.note_client_port(FIRST, 5001)
    keys.note_client_port(SECOND, 5002)
    _read(keys, FIRST, SECOND)
    assert scans == [(IN_GAME, [FIRST]), (JOINING, [SECOND])]


def test_an_unknown_connection_falls_back_to_the_largest_player(
    scans: list[tuple[int, list[bytes]]],
) -> None:
    keys = KeyProvider()
    keys.note_client_port(SECOND, 9999)
    _read(keys, FIRST, SECOND)
    assert scans == [(IN_GAME, [FIRST, SECOND])]


def test_a_stopped_lookup_scans_no_player(scans: list[tuple[int, list[bytes]]]) -> None:
    keys = KeyProvider()
    stop = StopToken()
    stop.set()
    keys._read([FIRST], stop, resident_only=True)  # pyright: ignore[reportPrivateUsage]
    assert scans == []


def test_no_player_means_no_scan(
    scans: list[tuple[int, list[bytes]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(splice_keys, 'find_windows_player_pid', lambda: None)
    monkeypatch.setattr(splice_keys, 'find_windows_player_ports', dict[int, int])
    _read(KeyProvider(), FIRST)
    assert scans == []
