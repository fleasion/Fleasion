"""TLS key lookups share bounded walks of process memory."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from libfleasion.keyscan import Secrets

from fleasion.proxy.transport.splice_keys import KEYLOG_WALKS, MEMORY_WALKS, KeyProvider, WalkPolicy

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from pathlib import Path

    from libfleasion.keyscan import StopToken

_LABEL = 'CLIENT_TRAFFIC_SECRET_0'
_SECRET = bytes.fromhex('cc' * 32)

_A, _B, _C = b'\xaa' * 32, b'\xbb' * 32, b'\xcc' * 32


@dataclass(frozen=True, slots=True)
class _Walk:
    """One walk the provider asked the fake memory for."""

    client_randoms: tuple[bytes, ...]
    resident_only: bool
    stop: StopToken


class _Memory:
    """A fake player's memory, holding the secrets of some client randoms.

    Each walk decides what it finds when it starts. Walks that `holds` picks
    then wait until the test releases them.
    """

    def __init__(
        self, *, held: Iterable[bytes] = (), holds: Callable[[_Walk], bool] | None = None
    ) -> None:
        self.held = set(held)
        self.walks: list[_Walk] = []
        self._holds = holds
        self._released = threading.Event()
        self._started = threading.Condition()

    def __call__(
        self, client_randoms: Sequence[bytes], stop: StopToken, /, *, resident_only: bool
    ) -> dict[bytes, Secrets]:
        walk = _Walk(tuple(client_randoms), resident_only, stop)
        found = {
            random: Secrets({_LABEL: _SECRET}) for random in client_randoms if random in self.held
        }
        with self._started:
            self.walks.append(walk)
            self._started.notify_all()
        if self._holds is not None and self._holds(walk):
            assert self._released.wait(timeout=5)
        return found

    def release(self) -> None:
        """Let every held walk, and every later one, finish."""
        self._released.set()

    async def started(self, count: int) -> None:
        """Wait until `count` walks have started."""

        def wait() -> bool:
            with self._started:
                return self._started.wait_for(lambda: len(self.walks) >= count, timeout=5)

        assert await asyncio.to_thread(wait)

    def history(self) -> list[tuple[tuple[bytes, ...], bool]]:
        """Each walk's client randoms, and whether it read only memory in RAM."""
        return [(walk.client_randoms, walk.resident_only) for walk in self.walks]


async def _lookups_wait() -> None:
    """Let lookups just started run until they wait for a walk."""
    await asyncio.sleep(0)


def test_lookups_waiting_during_a_walk_share_the_next_one() -> None:
    memory = _Memory(held=[_A, _B, _C], holds=lambda walk: walk.client_randoms == (_A,))
    provider = KeyProvider(policy=WalkPolicy(retry_delay=0, slots=1), reader=memory)

    async def run() -> None:
        first = asyncio.create_task(provider.get(_A, _LABEL))
        await memory.started(1)
        later = [asyncio.create_task(provider.get(random, _LABEL)) for random in (_B, _C)]
        await _lookups_wait()
        memory.release()
        assert await asyncio.gather(first, *later) == [_SECRET] * 3
        provider.clear()

    asyncio.run(run())
    assert memory.history() == [((_A,), True), ((_B, _C), True)]


def test_a_missed_connection_fails_after_its_walks_not_its_timeout() -> None:
    memory = _Memory()
    provider = KeyProvider(policy=WalkPolicy(retry_delay=0, max_walks=3, resident_walks=2), reader=memory)

    async def run() -> None:
        with pytest.raises(TimeoutError, match='missed this connection'):
            await asyncio.wait_for(provider.get(_A, _LABEL, wait_seconds=60), timeout=5)

        # Another label for the same connection gives up without walking again
        with pytest.raises(TimeoutError, match='missed this connection'):
            await provider.get(_A, 'SERVER_TRAFFIC_SECRET_0', wait_seconds=60)
        provider.clear()

    asyncio.run(run())
    assert memory.history() == [((_A,), True), ((_A,), True), ((_A,), False)]


def test_walks_of_memory_in_ram_never_share_with_walks_of_everything() -> None:
    memory = _Memory(held=[_B], holds=lambda walk: not walk.resident_only)
    provider = KeyProvider(policy=WalkPolicy(retry_delay=0, max_walks=2, resident_walks=1), reader=memory)

    async def run() -> None:
        missing = asyncio.create_task(provider.get(_A, _LABEL))
        await memory.started(2)

        # While the retry reads everything, a new lookup gets its own walk
        assert await provider.get(_B, _LABEL) == _SECRET
        memory.release()
        with pytest.raises(TimeoutError, match='missed this connection'):
            await missing
        provider.clear()

    asyncio.run(run())
    assert memory.history() == [((_A,), True), ((_A,), False), ((_B,), True)]


def test_a_walk_nobody_waits_for_is_stopped_and_not_counted() -> None:
    memory = _Memory(holds=lambda _walk: True)
    provider = KeyProvider(policy=WalkPolicy(retry_delay=0, max_walks=1), reader=memory)

    async def run() -> None:
        with pytest.raises(TimeoutError):
            await provider.get(_A, _LABEL, wait_seconds=0.01)
        assert memory.walks[0].stop.is_set()

        # With one walk allowed, a counted walk would fail this lookup at once
        memory.held.add(_A)
        memory.release()
        assert await provider.get(_A, _LABEL, wait_seconds=5) == _SECRET
        provider.clear()

    asyncio.run(run())
    assert memory.history() == [((_A,), True), ((_A,), True)]


def test_one_timeout_does_not_cancel_another_waiter() -> None:
    memory = _Memory(held=[_A, _B], holds=lambda walk: walk.client_randoms == (_A,))
    provider = KeyProvider(policy=WalkPolicy(retry_delay=0, slots=1), reader=memory)

    async def run() -> None:
        blocking = asyncio.create_task(provider.get(_A, _LABEL))
        await memory.started(1)
        long = asyncio.create_task(provider.get(_B, _LABEL, wait_seconds=5))
        with pytest.raises(TimeoutError):
            await provider.get(_B, _LABEL, wait_seconds=0.01)
        memory.release()
        assert await long == _SECRET
        assert await blocking == _SECRET
        provider.clear()

    asyncio.run(run())
    assert memory.history() == [((_A,), True), ((_B,), True)]


def test_a_failed_walk_raises_in_its_lookups() -> None:
    def unreadable(
        _client_randoms: Sequence[bytes], _stop: StopToken, /, *, resident_only: bool
    ) -> dict[bytes, Secrets]:
        msg = 'unreadable'
        raise PermissionError(msg)

    provider = KeyProvider(policy=WalkPolicy(retry_delay=0), reader=unreadable)

    async def run() -> None:
        with pytest.raises(PermissionError, match='unreadable'):
            await provider.get(_A, _LABEL)
        assert provider.pending_scan_count == 0
        provider.clear()

    asyncio.run(run())


def test_key_logs_are_reread_without_a_limit(tmp_path: Path) -> None:
    assert KeyProvider(tmp_path / 'client.keylog').policy is KEYLOG_WALKS
    assert KeyProvider().policy is MEMORY_WALKS
    assert KEYLOG_WALKS.max_walks is None

    reads = 0

    def keylog(
        client_randoms: Sequence[bytes], _stop: StopToken, /, *, resident_only: bool
    ) -> dict[bytes, Secrets]:
        nonlocal reads
        reads += 1
        return {random: Secrets({_LABEL: _SECRET}) for random in client_randoms} if reads == 5 else {}

    provider = KeyProvider(policy=WalkPolicy(retry_delay=0, max_walks=None), reader=keylog)

    async def run() -> None:
        assert await provider.get(_A, _LABEL) == _SECRET
        provider.clear()

    asyncio.run(run())
    assert reads == 5


def test_clearing_the_provider_wakes_every_lookup() -> None:
    memory = _Memory()
    provider = KeyProvider(policy=WalkPolicy(retry_delay=60), reader=memory)

    async def run() -> None:
        waiting = asyncio.create_task(provider.get(_A, _LABEL))
        await memory.started(1)
        provider.clear()
        with pytest.raises(ConnectionAbortedError):
            await asyncio.wait_for(waiting, timeout=5)

    asyncio.run(run())
