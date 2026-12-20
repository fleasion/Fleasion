"""TLS key lookups share bounded walks of process memory."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING

import pytest

from libfleasion.keyscan import Secrets

from fleasion.proxy.transport import splice_keys
from fleasion.proxy.transport.splice_keys import KeyProvider
from fleasion.utils.linux.client_keys import LinuxClientKey

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from libfleasion.keyscan import StopToken

_LABEL = 'CLIENT_TRAFFIC_SECRET_0'
_SECRET = bytes.fromhex('cc' * 32)

type _Read = Callable[[Sequence[bytes], StopToken], dict[bytes, Secrets]]


def _found(client_randoms: Sequence[bytes]) -> dict[bytes, Secrets]:
    return {random: Secrets({_LABEL: _SECRET}) for random in client_randoms}


def _provider(monkeypatch: pytest.MonkeyPatch, read: _Read, *, slots: int = 2) -> KeyProvider:
    monkeypatch.setattr(splice_keys, 'SCAN_SLOTS', slots)
    monkeypatch.setattr(splice_keys, 'RETRY_DELAY', 0.01)
    provider = KeyProvider(linux_client_key=LinuxClientKey.ROSEMARY)
    monkeypatch.setattr(provider, '_read', read)
    return provider


def test_lookups_waiting_during_a_walk_share_the_next_one(monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release = threading.Event(), threading.Event()
    walks: list[tuple[bytes, ...]] = []

    def read(client_randoms: Sequence[bytes], _stop: StopToken) -> dict[bytes, Secrets]:
        walks.append(tuple(client_randoms))
        entered.set()
        release.wait(timeout=2)
        return _found(client_randoms)

    provider = _provider(monkeypatch, read, slots=1)
    first, second, third = b'\x11' * 32, b'\x22' * 32, b'\x33' * 32

    async def run() -> None:
        blocking = asyncio.create_task(provider.get(first, _LABEL, wait_seconds=3))
        assert await asyncio.to_thread(entered.wait, 1)
        later = [
            asyncio.create_task(provider.get(random, _LABEL, wait_seconds=3))
            for random in (second, third)
        ]
        await asyncio.sleep(0.05)
        release.set()
        assert await asyncio.gather(blocking, *later) == [_SECRET] * 3
        provider.clear()

    asyncio.run(run())
    assert walks == [(first,), (second, third)]


def test_a_missed_connection_fails_after_its_walks_not_its_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    walks: list[tuple[bytes, ...]] = []

    def read(client_randoms: Sequence[bytes], _stop: StopToken) -> dict[bytes, Secrets]:
        walks.append(tuple(client_randoms))
        return {}

    provider = _provider(monkeypatch, read)
    missing = b'\x44' * 32

    async def run() -> None:
        started = time.monotonic()
        with pytest.raises(TimeoutError, match='missed this connection'):
            await provider.get(missing, _LABEL, wait_seconds=5)
        assert time.monotonic() - started < 1

        # Another label for the same connection gives up without walking again
        with pytest.raises(TimeoutError):
            await provider.get(missing, 'SERVER_TRAFFIC_SECRET_0', wait_seconds=5)
        provider.clear()

    asyncio.run(run())
    assert walks == [(missing,)] * splice_keys.MAX_WALKS


def test_a_walk_nobody_waits_for_is_stopped_and_not_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stops: list[StopToken] = []
    hidden = threading.Event()

    def read(client_randoms: Sequence[bytes], stop: StopToken) -> dict[bytes, Secrets]:
        stops.append(stop)
        if not hidden.is_set():
            return _found(client_randoms)
        deadline = time.monotonic() + 2
        while not stop.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)
        return {}

    provider = _provider(monkeypatch, read)
    target = b'\x55' * 32

    async def run() -> None:
        hidden.set()
        with pytest.raises(TimeoutError):
            await provider.get(target, _LABEL, wait_seconds=0.05)
        await asyncio.sleep(0.05)
        assert stops[0].is_set()
        assert provider.pending_scan_count == 0

        # The stopped walk read only part of memory, so it took no walk away
        hidden.clear()
        assert await provider.get(target, _LABEL, wait_seconds=1) == _SECRET
        provider.clear()

    asyncio.run(run())
    assert len(stops) == 2


def test_one_timeout_does_not_cancel_another_waiter(monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release = threading.Event(), threading.Event()
    blocked, target = b'\x66' * 32, b'\x77' * 32

    def read(client_randoms: Sequence[bytes], _stop: StopToken) -> dict[bytes, Secrets]:
        if blocked in client_randoms:
            entered.set()
            release.wait(timeout=2)
        return _found(client_randoms)

    provider = _provider(monkeypatch, read, slots=1)

    async def run() -> None:
        blocking = asyncio.create_task(provider.get(blocked, _LABEL, wait_seconds=3))
        assert await asyncio.to_thread(entered.wait, 1)
        short = asyncio.create_task(provider.get(target, _LABEL, wait_seconds=0.06))
        long = asyncio.create_task(provider.get(target, _LABEL, wait_seconds=3))
        with pytest.raises(TimeoutError):
            await short
        release.set()
        assert await long == _SECRET
        assert await blocking == _SECRET
        provider.clear()

    asyncio.run(run())


def test_a_failed_walk_raises_in_its_lookups(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(_client_randoms: Sequence[bytes], _stop: StopToken) -> dict[bytes, Secrets]:
        msg = 'unreadable'
        raise PermissionError(msg)

    provider = _provider(monkeypatch, read)

    async def run() -> None:
        with pytest.raises(PermissionError, match='unreadable'):
            await provider.get(b'\x88' * 32, _LABEL, wait_seconds=1)
        assert provider.pending_scan_count == 0
        provider.clear()

    asyncio.run(run())


def test_key_logs_are_reread_until_the_label_appears(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(splice_keys, 'KEYLOG_RETRY_DELAY', 0.01)
    provider = KeyProvider(tmp_path / 'client.keylog')
    target = b'\x99' * 32
    reads = 0

    def read(_client_randoms: Sequence[bytes], _stop: StopToken) -> dict[bytes, Secrets]:
        nonlocal reads
        reads += 1
        return _found([target]) if reads > splice_keys.MAX_WALKS + 1 else {}

    monkeypatch.setattr(provider, '_read', read)

    async def run() -> None:
        assert await provider.get(target, _LABEL, wait_seconds=2) == _SECRET
        provider.clear()

    asyncio.run(run())
    assert reads == splice_keys.MAX_WALKS + 2


def test_clearing_the_provider_wakes_every_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(_client_randoms: Sequence[bytes], _stop: StopToken) -> dict[bytes, Secrets]:
        return {}

    provider = _provider(monkeypatch, read)
    monkeypatch.setattr(splice_keys, 'RETRY_DELAY', 30)

    async def run() -> None:
        waiting = asyncio.create_task(provider.get(b'\xaa' * 32, _LABEL, wait_seconds=10))
        await asyncio.sleep(0.05)
        provider.clear()
        with pytest.raises(ConnectionAbortedError):
            await asyncio.wait_for(waiting, timeout=1)

    asyncio.run(run())
