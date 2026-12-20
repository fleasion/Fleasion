"""Bounded-lifetime traffic keys for local splice connections."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from libfleasion.keyscan import (
    Client,
    Secrets,
    StopToken,
    find_android_community_process,
    find_rosemary_pid,
    find_sober_pid,
    find_windows_player_pid,
    read_keylog,
    scan_android,
    scan_rosemary,
    scan_sober,
    scan_windows,
)

from fleasion.proxy.system import host_os
from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.linux.yama_ptrace import report_memory_access_denied
from fleasion.utils.logging import log_buffer
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
lazy from fleasion.utils.macos.rosemary import memory as macos_rosemary_memory

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

log = logging.getLogger(__name__)

type SecretMap = dict[bytes, Secrets]

SCAN_SLOTS = 2
"""Walks of process memory that run at once."""

MAX_WALKS = 2
"""Walks of process memory a client random takes part in before its lookups fail."""

RETRY_DELAY = 0.5
"""Seconds after a walk missed a client random before its next walk.

Memory mapped after a walk listed the process's regions can still hold the
connection.
"""

KEYLOG_RETRY_DELAY = 0.1
"""Seconds between reads of a key log the client is still writing."""

MAX_WALK_TARGETS = 32
"""Client randoms one walk looks for. The next walk takes any others."""

MAX_CACHED_CONNECTIONS = 4096
"""Connections whose secrets and walk counts are kept before they are cleared."""

_COMMUNITY_CLIENTS = {
    LinuxClientKey.CORDIAL: Client.CORDIAL,
    LinuxClientKey.NIGHTCAP: Client.NIGHTCAP,
    LinuxClientKey.MOCKTAIL: Client.MOCKTAIL,
}
"""The community Android player each Linux client key runs."""


def scan_threads() -> int:
    """Threads a walk of process memory reads with: half the CPUs, from 1 to 4.

    On a 6-CPU Windows VM in a Phantom Forces match, 4 threads walked its
    2.3 GB in about 40% of the single-threaded time, and more gained little.
    The rest of the CPUs stay free for the game.
    """
    return max(1, min(4, (os.cpu_count() or 1) // 2))


def _scan_rosemary_reporting_denial(
    pid: int, *, stop: StopToken, client_random: bytes | Sequence[bytes], threads: int = 1
) -> SecretMap:
    """Scan Rosemary, reporting a Yama ptrace denial once per player."""
    try:
        return scan_rosemary(pid, client_random=client_random, stop=stop, threads=threads)
    except PermissionError:
        # A denied /proc/<pid>/mem read is the actionable Yama signal;
        # ordinary key misses and network timeouts must not trigger this notice
        if not stop.is_set():
            report_memory_access_denied(pid)
        return {}


def _scan_sober_logging_skips(
    pid: int, *, stop: StopToken, client_random: bytes | Sequence[bytes], threads: int = 1
) -> SecretMap:
    """Scan Sober, logging large allocator arenas a missed lookup skipped."""
    scan = scan_sober(pid, client_random=client_random, stop=stop, threads=threads)
    if (skipped := scan.skipped) is not None:
        names = ', '.join(
            f'{arena.name} {arena.size // (1024 * 1024)} MiB' for arena in skipped.arenas
        )
        log_buffer.log(
            'TLS',
            f'Sober key lookup missed; skipped named anonymous memory: {names} '
            f'(scanned {skipped.scanned_regions} regions, '
            f'{skipped.scanned_bytes // (1024 * 1024)} MiB)',
        )
    return scan.secrets


@dataclass(frozen=True, slots=True)
class _Walk:
    """One walk of process memory that is running."""

    client_randoms: tuple[bytes, ...]
    stop: StopToken


class KeyProvider:
    """Provider for TLS traffic keys via keylog or memory scanner.

    Lookups waiting at the same time share walks of the player's memory. Each
    walk looks for every client random still missing when it starts, and ends
    once it has found them all. A client random takes part in at most
    `MAX_WALKS` walks of memory, after which its lookups fail at once instead
    of waiting out their timeout.
    """

    def __init__(
        self,
        keylog: Path | None = None,
        *,
        linux_client_key: LinuxClientKey | None = None,
        sober_native_keylog: Path | None = None,
    ) -> None:
        self.keylog = keylog
        self.linux_client_key = linux_client_key
        self.sober_native_keylog = sober_native_keylog
        self._keys: SecretMap = {}
        self._threads = scan_threads()

        # Lookups waiting, by client random and label, oldest first
        self._waiters: dict[tuple[bytes, str], int] = {}
        self._arrived: dict[bytes, float] = {}

        # Walks running, and how often each client random was walked for
        self._walks: dict[asyncio.Task[None], _Walk] = {}
        self._scanning: set[bytes] = set()
        self._walked: dict[bytes, int] = {}
        self._walk_ended: dict[bytes, float] = {}
        self._errors: dict[bytes, OSError | RuntimeError | ValueError] = {}

        # Set when a walk ends, then replaced for the next one
        self._progress = asyncio.Event()
        self._retry: asyncio.TimerHandle | None = None
        self._stop = StopToken()

    @property
    def _max_walks(self) -> int | None:
        """Walks a client random may take part in, unlimited for a key log."""
        return None if self.keylog is not None else MAX_WALKS

    @property
    def _retry_delay(self) -> float:
        """Seconds before a client random's next walk."""
        return KEYLOG_RETRY_DELAY if self.keylog is not None else RETRY_DELAY

    def _read(  # ruff: ignore[too-many-return-statements]
        self, client_randoms: Sequence[bytes], stop: StopToken
    ) -> SecretMap:
        if self.keylog is not None:
            return read_keylog(self.keylog)
        native_keys: SecretMap = {}
        if host_os.IS_LINUX and self.linux_client_key is LinuxClientKey.SOBER:
            if self.sober_native_keylog is not None:
                native_keys = read_keylog(self.sober_native_keylog)
            if all(client_random in native_keys for client_random in client_randoms):
                return native_keys
        threads = self._threads
        if host_os.IS_MACOS:
            if not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
                return {}
            return macos_rosemary_memory.scan_active(
                client_random=client_randoms, stop=stop, threads=threads
            )
        if host_os.IS_WINDOWS:
            pid = find_windows_player_pid()
            if not pid:
                return {}
            return scan_windows(pid, client_random=client_randoms, stop=stop, threads=threads)
        if host_os.IS_LINUX:
            # Never read another client's secrets merely because its process
            # is running. The active Fleasion selection owns this proxy.
            key = self.linux_client_key
            if key is not None and (client := _COMMUNITY_CLIENTS.get(key)) is not None:
                player = find_android_community_process(client)
                return (
                    scan_android(
                        player.pid, client_random=client_randoms, stop=stop, threads=threads
                    )
                    if player
                    else {}
                )
            if key is LinuxClientKey.SOBER:
                pid = find_sober_pid()
                found = (
                    _scan_sober_logging_skips(
                        pid, stop=stop, client_random=client_randoms, threads=threads
                    )
                    if pid
                    else {}
                )
                return {**found, **native_keys}
            if key is LinuxClientKey.ROSEMARY:
                pid = find_rosemary_pid()
                return (
                    _scan_rosemary_reporting_denial(
                        pid, stop=stop, client_random=client_randoms, threads=threads
                    )
                    if pid
                    else {}
                )
            if pid := find_rosemary_pid():
                return _scan_rosemary_reporting_denial(
                    pid, stop=stop, client_random=client_randoms, threads=threads
                )
            if player := find_android_community_process():
                return scan_android(
                    player.pid, client_random=client_randoms, stop=stop, threads=threads
                )
            if pid := find_sober_pid():
                return _scan_sober_logging_skips(
                    pid, stop=stop, client_random=client_randoms, threads=threads
                )
            return {}
        msg = f'Live splice key recovery is not supported on {sys.platform}'
        raise RuntimeError(msg)

    async def get(self, client_random: bytes, label: str, *, wait_seconds: float = 10.0) -> bytes:
        """Wait for and retrieve a secret for the given client_random and label.

        Parameters
        ----------
        client_random : bytes
            The connection's 32-byte TLS client random.
        label : str
            Secret label name (e.g. 'CLIENT_TRAFFIC_SECRET_0').
        wait_seconds : float, optional
            Maximum seconds to wait before raising TimeoutError.

        Returns
        -------
        bytes
            The recovered traffic secret.

        Raises
        ------
        TimeoutError
            When `wait_seconds` pass, or sooner once every walk of memory the
            connection may take part in has missed it.
        ConnectionAbortedError
            When the provider is cleared while the lookup waits.
        """
        key = (client_random, label)
        self._waiters[key] = self._waiters.get(key, 0) + 1
        self._arrived.setdefault(client_random, time.monotonic())
        try:
            async with asyncio.timeout(wait_seconds):
                return await self._wait_for_secret(client_random, label)
        finally:
            remaining = self._waiters.get(key, 0) - 1
            if remaining > 0:
                self._waiters[key] = remaining
            else:
                self._waiters.pop(key, None)
                if not any(waiting == client_random for waiting, _ in self._waiters):
                    self._arrived.pop(client_random, None)
                    self._errors.pop(client_random, None)
                self._stop_abandoned_walks()

    async def _wait_for_secret(self, client_random: bytes, label: str) -> bytes:
        while True:
            if self._stop.is_set():
                msg = 'Splice key provider has stopped'
                raise ConnectionAbortedError(msg)
            if (secret := self._secret(client_random, label)) is not None:
                return secret
            if (error := self._errors.pop(client_random, None)) is not None:
                raise error
            if client_random not in self._scanning and self._exhausted(client_random):
                msg = 'Every walk of process memory missed this connection'
                raise TimeoutError(msg)
            progress = self._progress
            self._dispatch()
            await progress.wait()

    def _secret(self, client_random: bytes, label: str) -> bytes | None:
        secrets = self._keys.get(client_random)
        return secrets.get(label) if secrets is not None else None

    def _exhausted(self, client_random: bytes) -> bool:
        """Whether a client random has taken part in every walk it may."""
        limit = self._max_walks
        return limit is not None and self._walked.get(client_random, 0) >= limit

    def _missing(self) -> Iterator[bytes]:
        """Each client random a waiting lookup lacks a secret for, oldest first."""
        seen: set[bytes] = set()
        for client_random, label in self._waiters:
            if client_random not in seen and self._secret(client_random, label) is None:
                seen.add(client_random)
                yield client_random

    def _dispatch(self) -> None:
        """Start walks for the client randoms due one, while a slot is free."""
        while not self._stop.is_set() and len(self._walks) < SCAN_SLOTS:
            now = time.monotonic()
            due: list[bytes] = []
            next_due: float | None = None
            for client_random in self._missing():
                # A failed walk's lookups raise its error before any retry
                if (
                    client_random in self._scanning
                    or client_random in self._errors
                    or self._exhausted(client_random)
                ):
                    continue
                ended = self._walk_ended.get(client_random)
                ready_at = now if ended is None else ended + self._retry_delay
                if ready_at > now:
                    next_due = ready_at if next_due is None else min(next_due, ready_at)
                    continue
                due.append(client_random)
                if len(due) == MAX_WALK_TARGETS:
                    break
            if not due:
                if next_due is not None and self._retry is None:
                    self._retry = asyncio.get_running_loop().call_later(
                        next_due - now, self._retry_due
                    )
                return
            walk = _Walk(tuple(due), StopToken())
            self._scanning.update(walk.client_randoms)
            self._walks[asyncio.create_task(self._walk(walk))] = walk

    def _retry_due(self) -> None:
        self._retry = None
        self._dispatch()

    async def _walk(self, walk: _Walk) -> None:
        """Walk process memory once for every client random in `walk`."""
        started = time.monotonic()
        first = min(self._arrived.get(random, started) for random in walk.client_randoms)
        found: SecretMap = {}
        failed = False
        try:
            found = await asyncio.to_thread(self._read, walk.client_randoms, walk.stop)
        except (OSError, RuntimeError, ValueError) as exc:
            # Nothing awaits a walk: its lookups raise what it raised
            failed = True
            for client_random in walk.client_randoms:
                self._errors[client_random] = exc
        finally:
            ended = time.monotonic()
            task = asyncio.current_task()
            if task is not None:
                self._walks.pop(task, None)
            self._scanning.difference_update(walk.client_randoms)
            if not self._stop.is_set():
                self._remember(walk, found, ended, failed=failed)
            self._log(walk, found, first, started, ended, failed=failed)
            self._progress.set()
            self._progress = asyncio.Event()
            self._dispatch()

    def _log(
        self,
        walk: _Walk,
        found: SecretMap,
        first: float,
        started: float,
        ended: float,
        *,
        failed: bool,
    ) -> None:
        """Log how long a walk took, from when its oldest lookup began waiting."""
        found_count = sum(client_random in found for client_random in walk.client_randoms)
        outcome = ' failed' if failed else ' stopped' if walk.stop.is_set() else ''
        log_buffer.log(
            'TLS',
            f'TLS key lookup: client={self.linux_client_key or "default"} '
            f'elapsed_ms={int((ended - first) * 1000)} '
            f'queue_ms={int((started - first) * 1000)} '
            f'scan_ms={int((ended - started) * 1000)} '
            f'threads={self._threads} targets={len(walk.client_randoms)} '
            f'found={found_count}{outcome}',
        )

    def _remember(self, walk: _Walk, found: SecretMap, ended: float, *, failed: bool) -> None:
        """Keep what a walk found, and count it for each client random it covered."""
        if len(self._keys) >= MAX_CACHED_CONNECTIONS:
            self._keys.clear()
        self._keys.update(found)

        # A stopped walk read only part of memory, and a failed one none
        if walk.stop.is_set() or failed:
            return
        if len(self._walked) >= MAX_CACHED_CONNECTIONS:
            self._walked.clear()
            self._walk_ended.clear()
        for client_random in walk.client_randoms:
            self._walked[client_random] = self._walked.get(client_random, 0) + 1
            self._walk_ended[client_random] = ended

    def _stop_abandoned_walks(self) -> None:
        """Stop each walk that no waiting lookup needs any more."""
        waiting = {client_random for client_random, _ in self._waiters}
        for walk in self._walks.values():
            if waiting.isdisjoint(walk.client_randoms):
                walk.stop.set()

    @property
    def pending_scan_count(self) -> int:
        """Number of walks of process memory running."""
        return len(self._walks)

    def clear(self) -> None:
        """Signal provider to stop and clear cached keys."""
        self._stop.set()
        for walk in self._walks.values():
            walk.stop.set()
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        self._keys.clear()
        self._progress.set()
