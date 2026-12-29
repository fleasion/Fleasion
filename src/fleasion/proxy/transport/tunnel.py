"""Plain TCP upstreams for CONNECT tunnels the proxy does not decrypt."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fleasion.proxy.errors import describe_exception
from fleasion.proxy.http.relay import StreamProgress, copy_stream
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from fleasion.proxy.types import ProxyRequestLogEntry

# One getaddrinfo result: family, type, protocol, canonical name and address
type _AddrInfo = tuple[
    socket.AddressFamily,
    socket.SocketKind,
    int,
    str,
    tuple[str, int] | tuple[str, int, int, int] | tuple[int, bytes],
]

CONNECT_TIMEOUT = 10.0

# At most this many resolved addresses are tried before giving up
MAX_CANDIDATES = 3


@dataclass(frozen=True, slots=True)
class TunnelConnectResult:
    """An open upstream connection, or the reason none could be opened."""

    reader: asyncio.StreamReader | None
    writer: asyncio.StreamWriter | None
    endpoint: str | None = None
    error: str | None = None
    address: str | None = None


@dataclass(slots=True)
class TunnelProgress:
    """Summarize the ordinary CONNECT tunnel used by our own diagnostic."""

    endpoint: str | None = None
    address: str | None = None
    loop: str = ''
    upload: StreamProgress = field(default_factory=StreamProgress)
    download: StreamProgress = field(default_factory=StreamProgress)

    def summary(self) -> str:
        if self.endpoint is None:
            return ''

        def counts(stream: StreamProgress) -> str:
            detail = f' ({stream.stopped})' if stream.stopped else ''
            return f'{stream.received}/{stream.drained}{detail}'

        return (
            f'; plain tunnel via {self.endpoint} ({self.loop}), bytes read/drained: '
            f'to server={counts(self.upload)}, to client={counts(self.download)}'
        )


# Only the local probe registers a socket, before sending CONNECT. The
# listener and the blocking probe run on different threads
_probes: dict[tuple[object, object], TunnelProgress] = {}
_probe_lock = threading.Lock()


@contextlib.contextmanager
def observe_tunnel(connection: socket.socket) -> Generator[TunnelProgress]:
    progress = TunnelProgress()
    try:
        key = (connection.getsockname(), connection.getpeername())
    except OSError:
        yield progress
        return
    with _probe_lock:
        _probes[key] = progress
    try:
        yield progress
    finally:
        with _probe_lock:
            _probes.pop(key, None)


def _probe_for(writer: asyncio.StreamWriter) -> TunnelProgress | None:
    if not _probes:
        return None
    key = (writer.get_extra_info('peername'), writer.get_extra_info('sockname'))
    with _probe_lock:
        return _probes.get(key)


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _stream_candidates(addr_info: Iterable[_AddrInfo]) -> list[tuple[int, str]]:
    """Return unique (family, address) pairs, IPv4 first."""
    candidates: list[tuple[int, str]] = []
    for family, socktype, _protocol, _canonname, sockaddr in addr_info:
        if family not in {socket.AF_INET, socket.AF_INET6} or socktype != socket.SOCK_STREAM:
            continue
        address = sockaddr[0]
        if not isinstance(address, str):
            continue
        key = (int(family), address)
        if key not in candidates:
            candidates.append(key)
    candidates.sort(key=lambda candidate: candidate[0] != socket.AF_INET)
    return candidates


def _attempt_candidates(candidates: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Pick the bounded set of addresses to try.

    IPv4 stays preferred, but a large A-record set may not use up every
    attempt before an IPv6 address gets one.
    """
    attempts = candidates[:MAX_CANDIDATES]
    if any(family == socket.AF_INET6 for family, _ in attempts):
        return attempts
    ipv6 = next((candidate for candidate in candidates if candidate[0] == socket.AF_INET6), None)
    if ipv6 is not None:
        attempts[-1] = ipv6
    return attempts


async def open_tunnel(
    host: str, port: int, *, timeout: float = CONNECT_TIMEOUT
) -> TunnelConnectResult:
    """Open a plain TCP upstream for a CONNECT tunnel.

    The client performs the TLS handshake itself after the CONNECT 200. The
    name is resolved here so a broken IPv6 route cannot use up the whole
    budget before a working IPv4 address is tried.
    """
    started = time.monotonic()
    loop = asyncio.get_running_loop()

    # Resolve
    try:
        addr_info = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout=timeout
        )
    except (OSError, TimeoutError) as exc:
        return TunnelConnectResult(
            reader=None,
            writer=None,
            error=(
                f'phase=dns host={host} port={port} elapsed_ms={_elapsed_ms(started)} '
                f'exception={describe_exception(exc)} repr={exc!r}'
            ),
        )
    candidates = _stream_candidates(addr_info)
    if not candidates:
        return TunnelConnectResult(
            reader=None,
            writer=None,
            error=(
                f'phase=dns host={host} port={port} elapsed_ms={_elapsed_ms(started)} '
                'no_stream_candidates'
            ),
        )

    # Connect, sharing what is left of the budget between the remaining candidates.
    # Most Roblox names have one usable address, so it gets the whole budget
    attempts = _attempt_candidates(candidates)
    failures: list[str] = []
    for index, (family, address) in enumerate(attempts):
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            failures.append('phase=connect budget_exhausted')
            break

        attempt_started = time.monotonic()
        family_name = 'IPv4' if family == socket.AF_INET else 'IPv6'
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(address, port, family=family),
                timeout=remaining / (len(attempts) - index),
            )
        except (OSError, TimeoutError) as exc:
            failures.append(
                f'phase=connect family={family_name} ip={address} '
                f'elapsed_ms={_elapsed_ms(attempt_started)} '
                f'exception={describe_exception(exc)} repr={exc!r}'
            )
            continue
        return TunnelConnectResult(
            reader=reader, writer=writer, endpoint=f'{family_name} {address}', address=address
        )

    return TunnelConnectResult(
        reader=None,
        writer=None,
        error=(
            f'host={host} port={port} total_elapsed_ms={_elapsed_ms(started)} '
            f'candidates={len(candidates)} attempts=[{"; ".join(failures)}]'
        ),
    )


#
# Serving a tunnel
#

_ESTABLISHED = b'HTTP/1.1 200 Connection Established\r\nProxy-Agent: Fleasion\r\n\r\n'
_BAD_GATEWAY = b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n'
_CLIENT_GONE = (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError, OSError)


async def serve_tunnel(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    host: str,
    port: int,
    log_entry: ProxyRequestLogEntry | None = None,
) -> None:
    """Answer a CONNECT and relay its bytes without decrypting them.

    Download size and timing are tallied onto *log_entry* for the Proxy tab.
    """
    started = time.time()
    result = await open_tunnel(host, port)
    if result.writer is None or result.reader is None:
        log_buffer.log(
            'Proxy',
            f'Explicit proxy tunnel failed for {host}:{port}: {result.error or "unknown error"}',
        )
        client_writer.write(_BAD_GATEWAY)
        if log_entry is not None:
            log_entry['status'] = 502
            log_entry['ms'] = round((time.time() - started) * 1000)
        with contextlib.suppress(*_CLIENT_GONE):
            await client_writer.drain()
        client_writer.close()
        return
    upstream_reader, upstream_writer = result.reader, result.writer
    probe = _probe_for(client_writer)
    if probe is not None:
        probe.address = result.address
        probe.loop = type(asyncio.get_running_loop()).__name__
        probe.endpoint = result.endpoint or 'unknown'

    # Roblox can close the socket while the answer is in flight during a failed launch
    client_writer.write(_ESTABLISHED)
    try:
        await client_writer.drain()
    except _CLIENT_GONE:
        upstream_writer.close()
        client_writer.close()
        return

    async def pipe(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        entry: ProxyRequestLogEntry | None = None,
    ) -> None:
        progress = None
        if probe is not None:
            progress = probe.upload if reader is client_reader else probe.download
        try:
            await copy_stream(reader, writer, entry, started, progress=progress)
        except _CLIENT_GONE as exc:
            if progress is not None:
                progress.stopped = type(exc).__name__
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    try:
        await asyncio.gather(
            pipe(client_reader, upstream_writer),
            pipe(upstream_reader, client_writer, log_entry),
        )
    finally:
        for writer in (upstream_writer, client_writer):
            with contextlib.suppress(Exception):
                writer.close()
