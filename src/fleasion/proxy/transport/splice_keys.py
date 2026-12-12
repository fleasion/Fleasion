"""Bounded-lifetime traffic keys for local splice connections."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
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
    from pathlib import Path

log = logging.getLogger(__name__)

type SecretMap = dict[bytes, Secrets]

MIN_REFRESH_INTERVAL = 0.1
MAX_CACHED_CONNECTIONS = 4096
MAX_PENDING_SCANS = 16

_COMMUNITY_CLIENTS = {
    LinuxClientKey.CORDIAL: Client.CORDIAL,
    LinuxClientKey.NIGHTCAP: Client.NIGHTCAP,
    LinuxClientKey.MOCKTAIL: Client.MOCKTAIL,
}
"""The community Android player each Linux client key runs."""


def _scan_rosemary_reporting_denial(
    pid: int, *, stop: StopToken, client_random: bytes
) -> SecretMap:
    """Scan Rosemary, reporting a Yama ptrace denial once per player."""
    try:
        return scan_rosemary(pid, client_random=client_random, stop=stop)
    except PermissionError:
        # A denied /proc/<pid>/mem read is the actionable Yama signal;
        # ordinary key misses and network timeouts must not trigger this notice
        if not stop.is_set():
            report_memory_access_denied(pid)
        return {}


def _scan_sober_logging_skips(pid: int, *, stop: StopToken, client_random: bytes) -> SecretMap:
    """Scan Sober, logging large allocator arenas a missed lookup skipped."""
    scan = scan_sober(pid, client_random=client_random, stop=stop)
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


class KeyProvider:
    """Provider for TLS traffic keys via keylog or memory scanner."""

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
        self._scan_slots = asyncio.Semaphore(2)
        self._inflight: dict[bytes, asyncio.Task[None]] = {}
        self._running_scans: set[bytes] = set()
        self._waiters: dict[bytes, int] = {}
        self._last_refresh: dict[bytes, float] = {}
        self._stop = StopToken()

    def _read(self, client_random: bytes) -> SecretMap:  # ruff: ignore[too-many-return-statements]
        if self.keylog is not None:
            return read_keylog(self.keylog)
        native_keys: SecretMap = {}
        if host_os.IS_LINUX and self.linux_client_key is LinuxClientKey.SOBER:
            if self.sober_native_keylog is not None:
                native_keys = read_keylog(self.sober_native_keylog)
            if client_random in native_keys:
                return native_keys
        stop = self._stop
        if host_os.IS_MACOS:
            if not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
                return {}
            return macos_rosemary_memory.scan_active(client_random=client_random, stop=stop)
        if host_os.IS_WINDOWS:
            pid = find_windows_player_pid()
            return scan_windows(pid, client_random=client_random, stop=stop) if pid else {}
        if host_os.IS_LINUX:
            # Never read another client's secrets merely because its process
            # is running. The active Fleasion selection owns this proxy.
            key = self.linux_client_key
            if key is not None and (client := _COMMUNITY_CLIENTS.get(key)) is not None:
                player = find_android_community_process(client)
                return (
                    scan_android(player.pid, client_random=client_random, stop=stop)
                    if player
                    else {}
                )
            if key is LinuxClientKey.SOBER:
                pid = find_sober_pid()
                found = (
                    _scan_sober_logging_skips(pid, stop=stop, client_random=client_random)
                    if pid
                    else {}
                )
                return {**found, **native_keys}
            if key is LinuxClientKey.ROSEMARY:
                pid = find_rosemary_pid()
                return (
                    _scan_rosemary_reporting_denial(pid, stop=stop, client_random=client_random)
                    if pid
                    else {}
                )
            if pid := find_rosemary_pid():
                return _scan_rosemary_reporting_denial(pid, stop=stop, client_random=client_random)
            if player := find_android_community_process():
                return scan_android(player.pid, client_random=client_random, stop=stop)
            if pid := find_sober_pid():
                return _scan_sober_logging_skips(pid, stop=stop, client_random=client_random)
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
        """
        self._waiters[client_random] = self._waiters.get(client_random, 0) + 1
        try:
            async with asyncio.timeout(wait_seconds):
                return await self._wait_for_secret(client_random, label)
        finally:
            remaining = self._waiters.get(client_random, 0) - 1
            if remaining > 0:
                self._waiters[client_random] = remaining
            else:
                self._waiters.pop(client_random, None)
                task = self._inflight.get(client_random)
                if task is not None and client_random not in self._running_scans:
                    # The caller is gone: discard queued work before it burns
                    # precious Windows process-memory scan slots
                    task.cancel()
                    self._inflight.pop(client_random, None)

    async def _scan_for_secret(self, client_random: bytes) -> None:
        """Bound process scans without blocking unrelated TLS connections."""
        started = time.monotonic()
        entered_scan = False
        try:
            async with self._scan_slots:
                if self._stop.is_set() or not self._waiters.get(client_random):
                    return
                entered_scan = True
                self._running_scans.add(client_random)
                scan_started = time.monotonic()
                found = await asyncio.to_thread(self._read, client_random)
                scan_ended = time.monotonic()
                if not self._stop.is_set():
                    if len(self._keys) >= MAX_CACHED_CONNECTIONS:
                        self._keys.clear()
                    self._keys.update(found)
                elapsed = scan_ended - started
                if elapsed >= 1.0:
                    log_buffer.log(
                        'TLS',
                        f'Slow TLS key lookup: client={self.linux_client_key or "default"} '
                        f'elapsed_ms={int(elapsed * 1000)} '
                        f'queue_ms={int((scan_started - started) * 1000)} '
                        f'scan_ms={int((scan_ended - scan_started) * 1000)} '
                        f'found={client_random in found}',
                    )
        finally:
            self._running_scans.discard(client_random)
            if entered_scan:
                if len(self._last_refresh) >= MAX_CACHED_CONNECTIONS:
                    self._last_refresh.clear()
                self._last_refresh[client_random] = time.monotonic()
            if self._inflight.get(client_random) is asyncio.current_task():
                self._inflight.pop(client_random, None)

    async def _wait_for_secret(self, client_random: bytes, label: str) -> bytes:
        while True:
            if self._stop.is_set():
                msg = 'Splice key provider has stopped'
                raise ConnectionAbortedError(msg)
            secrets = self._keys.get(client_random)
            secret = secrets.get(label) if secrets is not None else None
            if secret is not None:
                return secret
            scan_task = self._inflight.get(client_random)
            if (
                scan_task is None
                and len(self._inflight) < MAX_PENDING_SCANS
                and time.monotonic() - self._last_refresh.get(client_random, 0.0)
                >= MIN_REFRESH_INTERVAL
            ):
                scan_task = asyncio.create_task(self._scan_for_secret(client_random))
                self._inflight[client_random] = scan_task
                # A timed-out caller must not abandon a still-running memory scan
                scan_task.add_done_callback(
                    lambda done: done.exception() if not done.cancelled() else None
                )
            if scan_task is not None:
                await asyncio.shield(scan_task)
            else:
                await asyncio.sleep(0.05)

    @property
    def pending_scan_count(self) -> int:
        """Number of in-flight and queued memory scans."""
        return len(self._inflight)

    def clear(self) -> None:
        """Signal provider to stop and clear cached keys."""
        self._stop.set()
        for random, task in tuple(self._inflight.items()):
            if random not in self._running_scans:
                task.cancel()
        self._keys.clear()
