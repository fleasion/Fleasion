"""Bounded-lifetime traffic keys for local splice connections."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Protocol

from libfleasion.keyscan import (
    Client,
    Secrets,
    StopToken,
    find_android_community_process,
    find_rosemary_pid,
    find_sober_pid,
    find_windows_player_pid,
    find_windows_player_ports,
    read_keylog,
    scan_android,
    scan_rosemary,
    scan_sober,
    scan_windows,
)

from fleasion.proxy.system import host_os
from fleasion.utils.linux.client_keys import ROSEMARY_CLIENT_KEYS, LinuxClientKey
from fleasion.utils.linux.yama_ptrace import report_memory_access_denied
from fleasion.utils.logging import log_buffer
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
lazy from fleasion.utils.linux import client_registry as linux_clients
lazy from fleasion.utils.macos.rosemary import memory as macos_rosemary_memory

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

log = logging.getLogger(__name__)

type SecretMap = dict[bytes, Secrets]


@dataclass(frozen=True, slots=True)
class WalkPolicy:
    """How lookups walk a player's memory for their secrets."""

    slots: int = 2
    """Walks that run at once."""

    max_walks: int | None = 3
    """Walks a client random takes part in before its lookups fail, or `None` for no limit."""

    resident_walks: int = 2
    """A client random's first walks, which read only memory the player holds in RAM.

    A live connection's memory is in RAM, and reading the rest would page it
    in: from disk, or as fresh pages the player never touched, which grows its
    working set. A second resident walk also covers memory mapped after the
    first listed the player's regions. Later walks read everything, in case
    the connection was idle long enough to be paged out.
    """

    retry_delay: float = 0.5
    """Seconds after a walk missed a client random before its next walk."""

    max_targets: int = 32
    """Client randoms one walk looks for. The next walk takes any others."""


MEMORY_WALKS = WalkPolicy()
"""How lookups walk a player's memory."""

KEYLOG_WALKS = WalkPolicy(max_walks=None, resident_walks=0, retry_delay=0.1)
"""How lookups reread a key log, which costs almost nothing and the client may still be writing."""


class Reader(Protocol):
    """Reads the secrets of every connection found for some client randoms."""

    def __call__(
        self, client_randoms: Sequence[bytes], stop: StopToken, /, *, resident_only: bool
    ) -> SecretMap: ...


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
    pid: int,
    *,
    stop: StopToken,
    client_random: bytes | Sequence[bytes],
    threads: int = 1,
    resident_only: bool = False,
) -> SecretMap:
    """Scan Rosemary, reporting a Yama ptrace denial once per player."""
    try:
        return scan_rosemary(
            pid,
            client_random=client_random,
            stop=stop,
            threads=threads,
            resident_only=resident_only,
        )
    except PermissionError:
        # A denied /proc/<pid>/mem read is the actionable Yama signal;
        # ordinary key misses and network timeouts must not trigger this notice
        if not stop.is_set():
            report_memory_access_denied(pid)
        return {}


def _scan_sober_logging_skips(
    pid: int,
    *,
    stop: StopToken,
    client_random: bytes | Sequence[bytes],
    threads: int = 1,
    resident_only: bool = False,
) -> SecretMap:
    """Scan Sober, logging large allocator arenas a missed lookup skipped."""
    scan = scan_sober(
        pid,
        client_random=client_random,
        stop=stop,
        threads=threads,
        resident_only=resident_only,
    )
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
    resident_only: bool


class KeyProvider:
    """Provider for TLS traffic keys via keylog or memory scanner.

    Lookups waiting at the same time share walks of the player's memory. Each
    walk looks for every client random still missing when it starts, and ends
    once it has found them all. A client random takes part in at most the
    policy's `max_walks` walks, after which its lookups fail at once instead
    of waiting out their timeout.

    Parameters
    ----------
    keylog : Path | None, optional
        An NSS key log to read instead of the player's memory.
    linux_client_key : LinuxClientKey | None, optional
        The Linux client whose player to scan.
    sober_native_keylog : Path | None, optional
        A key log Sober's own bootstrap writes, read before its memory.
    policy : WalkPolicy | None, optional
        How lookups walk, by default `KEYLOG_WALKS` with a key log and
        `MEMORY_WALKS` without.
    reader : Reader | None, optional
        What reads the secrets, by default this platform's key log or memory
        scan.
    """

    def __init__(
        self,
        keylog: Path | None = None,
        *,
        linux_client_key: LinuxClientKey | None = None,
        sober_native_keylog: Path | None = None,
        policy: WalkPolicy | None = None,
        reader: Reader | None = None,
    ) -> None:
        self.keylog = keylog
        self.linux_client_key = linux_client_key
        self.sober_native_keylog = sober_native_keylog
        self.policy = policy or (KEYLOG_WALKS if keylog is not None else MEMORY_WALKS)
        self._reader: Reader = reader or self._read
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

        # The client's local port of each connection, which names its player
        self._client_ports: dict[bytes, int] = {}

        # Set when secrets arrive or a walk ends, then replaced for the next time
        self._progress = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._retry: asyncio.TimerHandle | None = None
        self._stop = StopToken()

    def _read(  # ruff: ignore[too-many-return-statements]
        self, client_randoms: Sequence[bytes], stop: StopToken, *, resident_only: bool = False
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
                client_random=client_randoms,
                stop=stop,
                threads=threads,
                resident_only=resident_only,
            )
        if host_os.IS_WINDOWS:
            return self._scan_windows_players(client_randoms, stop, resident_only=resident_only)
        if host_os.IS_LINUX:
            # Never read another client's secrets merely because its process
            # is running. The active Fleasion selection owns this proxy.
            key = self.linux_client_key
            if key is not None and (client := _COMMUNITY_CLIENTS.get(key)) is not None:
                found: SecretMap = {}
                if player := find_android_community_process(client):
                    found = scan_android(
                        player.pid,
                        client_random=client_randoms,
                        stop=stop,
                        threads=threads,
                        resident_only=resident_only,
                    )
                if key is LinuxClientKey.CORDIAL and (
                    pid := linux_clients.cordial_macos_player_pid()
                ):
                    found |= _scan_rosemary_reporting_denial(
                        pid,
                        stop=stop,
                        client_random=client_randoms,
                        threads=threads,
                        resident_only=resident_only,
                    )
                return found
            if key is LinuxClientKey.SOBER:
                pid = find_sober_pid()
                found = (
                    _scan_sober_logging_skips(
                        pid,
                        stop=stop,
                        client_random=client_randoms,
                        threads=threads,
                        resident_only=resident_only,
                    )
                    if pid
                    else {}
                )
                return {**found, **native_keys}
            if key in ROSEMARY_CLIENT_KEYS or key is LinuxClientKey.NIGHTCAP_MAC:
                # Nightcap Mac runs the same Player, only not through Rosemary
                pid = (
                    find_rosemary_pid()
                    if key in ROSEMARY_CLIENT_KEYS
                    else linux_clients.nightcap_mac_player_pid()
                )
                return (
                    _scan_rosemary_reporting_denial(
                        pid,
                        stop=stop,
                        client_random=client_randoms,
                        threads=threads,
                        resident_only=resident_only,
                    )
                    if pid
                    else {}
                )
            if pid := find_rosemary_pid():
                return _scan_rosemary_reporting_denial(
                    pid,
                    stop=stop,
                    client_random=client_randoms,
                    threads=threads,
                    resident_only=resident_only,
                )
            if player := find_android_community_process():
                return scan_android(
                    player.pid,
                    client_random=client_randoms,
                    stop=stop,
                    threads=threads,
                    resident_only=resident_only,
                )
            if pid := find_sober_pid():
                return _scan_sober_logging_skips(
                    pid,
                    stop=stop,
                    client_random=client_randoms,
                    threads=threads,
                    resident_only=resident_only,
                )
            return {}
        msg = f'Live splice key recovery is not supported on {sys.platform}'
        raise RuntimeError(msg)

    def _scan_windows_players(
        self, client_randoms: Sequence[bytes], stop: StopToken, *, resident_only: bool
    ) -> SecretMap:
        """Scan the player behind each connection, as several may be running.

        Each player's secrets are handed over before the next one is scanned.
        """
        found: SecretMap = {}
        remaining = self._randoms_by_player(client_randoms)
        while remaining and not stop.is_set():
            pid = next(iter(remaining))
            randoms = remaining.pop(pid)
            secrets = scan_windows(
                pid,
                client_random=randoms,
                stop=stop,
                threads=self._threads,
                resident_only=resident_only,
            )
            found.update(secrets)
            if secrets and remaining and self._loop is not None:
                self._loop.call_soon_threadsafe(self._keep_early, secrets)
        return found

    def _keep_early(self, secrets: SecretMap) -> None:
        """Wake the lookups a walk has already answered while it goes on."""
        if self._stop.is_set():
            return
        self._keys.update(secrets)
        self._wake_lookups()

    def _wake_lookups(self) -> None:
        """Have every waiting lookup check again for its secret."""
        self._progress.set()
        self._progress = asyncio.Event()

    def _randoms_by_player(self, client_randoms: Sequence[bytes]) -> dict[int, list[bytes]]:
        """Group client randoms by the PID of the player that sent them.

        One whose player cannot be told apart goes to the largest player, which
        comes last as it takes the longest to scan.
        """
        ports = find_windows_player_ports()
        largest = find_windows_player_pid()
        randoms: dict[int, list[bytes]] = {}
        for client_random in client_randoms:
            port = self._client_ports.get(client_random)
            pid = largest if port is None else ports.get(port, largest)
            if pid is not None:
                randoms.setdefault(pid, []).append(client_random)
        if largest in randoms:
            randoms[largest] = randoms.pop(largest)
        return randoms

    def note_client_port(self, client_random: bytes, port: int) -> None:
        """Remember the local port a connection came from, to scan the player behind it."""
        if len(self._client_ports) >= MAX_CACHED_CONNECTIONS:
            del self._client_ports[next(iter(self._client_ports))]
        self._client_ports[client_random] = port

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
        limit = self.policy.max_walks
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
        policy = self.policy
        while not self._stop.is_set() and len(self._walks) < policy.slots:
            now = time.monotonic()
            due: list[bytes] = []
            next_due: float | None = None
            resident_only: bool | None = None
            for client_random in self._missing():
                # A failed walk's lookups raise its error before any retry
                if (
                    client_random in self._scanning
                    or client_random in self._errors
                    or self._exhausted(client_random)
                ):
                    continue
                ended = self._walk_ended.get(client_random)
                ready_at = now if ended is None else ended + policy.retry_delay
                if ready_at > now:
                    next_due = ready_at if next_due is None else min(next_due, ready_at)
                    continue
                # Walks reading only memory in RAM and walks reading
                # everything never mix, so a retry pages in no more than
                # its own lookups need
                first_walks = self._walked.get(client_random, 0) < policy.resident_walks
                if resident_only is None:
                    resident_only = first_walks
                elif first_walks != resident_only:
                    continue
                due.append(client_random)
                if len(due) == policy.max_targets:
                    break
            if not due:
                if next_due is not None and self._retry is None:
                    self._retry = asyncio.get_running_loop().call_later(
                        next_due - now, self._retry_due
                    )
                return
            walk = _Walk(tuple(due), StopToken(), resident_only=bool(resident_only))
            self._scanning.update(walk.client_randoms)
            self._walks[asyncio.create_task(self._walk(walk))] = walk

    def _retry_due(self) -> None:
        self._retry = None
        self._dispatch()

    async def _walk(self, walk: _Walk) -> None:
        """Walk process memory once for every client random in `walk`."""
        self._loop = asyncio.get_running_loop()
        started = time.monotonic()
        first = min(self._arrived.get(random, started) for random in walk.client_randoms)
        found: SecretMap = {}
        failed = False
        try:
            found = await asyncio.to_thread(
                partial(self._reader, resident_only=walk.resident_only),
                walk.client_randoms,
                walk.stop,
            )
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
            self._wake_lookups()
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
            f'threads={self._threads} memory={"resident" if walk.resident_only else "all"} '
            f'targets={len(walk.client_randoms)} '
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
