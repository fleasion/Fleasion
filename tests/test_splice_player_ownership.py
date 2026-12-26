"""Each connection's keys come from the Player that opened it, not the largest one."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, cast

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
    assert scans == [(JOINING, [SECOND]), (IN_GAME, [FIRST])]


def test_a_joining_player_does_not_wait_for_the_largest_one(
    scans: list[tuple[int, list[bytes]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    answered = threading.Event()
    secrets = cast('Secrets', {'LABEL': b'secret'})

    def scan(pid: int, *, client_random: Sequence[bytes], **_: object) -> dict[bytes, Secrets]:
        scans.append((pid, list(client_random)))
        if pid == JOINING:
            return {SECOND: secrets}
        assert answered.wait(5)
        return {}

    async def look_up() -> bytes:
        keys = KeyProvider()
        keys.note_client_port(FIRST, 5001)
        keys.note_client_port(SECOND, 5002)
        in_game = asyncio.create_task(keys.get(FIRST, 'LABEL'))
        try:
            return await keys.get(SECOND, 'LABEL', wait_seconds=2.0)
        finally:
            answered.set()
            in_game.cancel()
            await asyncio.gather(in_game, return_exceptions=True)

    monkeypatch.setattr(splice_keys, 'scan_windows', scan)
    assert asyncio.run(look_up()) == b'secret'
    assert scans[0] == (JOINING, [SECOND])


def test_a_lookup_that_succeeds_is_not_logged_as_stopped(
    scans: list[tuple[int, list[bytes]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    lines: list[str] = []

    def log(_category: str, message: str) -> None:
        lines.append(message)

    def scan(pid: int, *, client_random: Sequence[bytes], **_: object) -> dict[bytes, Secrets]:
        scans.append((pid, list(client_random)))
        return {FIRST: cast('Secrets', {'LABEL': b'secret'})}

    async def look_up() -> None:
        keys = KeyProvider()
        await keys.get(FIRST, 'LABEL', wait_seconds=2.0)
        while keys.pending_scan_count:
            await asyncio.sleep(0)

    monkeypatch.setattr(splice_keys, 'scan_windows', scan)
    monkeypatch.setattr(splice_keys.log_buffer, 'log', log)
    asyncio.run(look_up())
    assert [line.endswith('found=1') for line in lines] == [True]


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
