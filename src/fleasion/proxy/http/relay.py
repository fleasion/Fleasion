"""Streaming relays that forward bytes as they arrive instead of buffering whole bodies."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from .reader import (
    BODY_READ_CHUNK,
    body_framing,
    check_trailer_line,
    chunk_size,
    read_body_bytes,
    read_body_line,
    read_some,
)

if TYPE_CHECKING:
    from fleasion.proxy.types import ProxyRequestLogEntry

    from .message import Headers


class ByteSink(Protocol):
    """The writing half of a connection."""

    def write(self, data: bytes) -> None: ...

    async def drain(self) -> None: ...


async def relay_body(
    reader: asyncio.StreamReader,
    writer: ByteSink,
    headers: Headers,
    header_block: bytes,
    *,
    has_body: bool,
) -> int:
    """Stream an unchanged response with bounded buffering and backpressure.

    The upstream framing is preserved exactly, chunk extensions and trailers
    included, so the client sees the first byte without waiting for the rest.

    Returns
    -------
    int
        The number of payload bytes relayed, excluding framing.
    """
    if not has_body:
        writer.write(header_block)
        await writer.drain()
        return 0

    # Validate framing before any byte reaches the client
    chunked, length = body_framing(headers)
    writer.write(header_block)
    await writer.drain()

    if not chunked:
        context = 'content-length body' if length is not None else 'close-delimited body'
        return await _forward_bytes(reader, writer, length, context=context)
    return await _relay_chunks(reader, writer)


async def _forward_bytes(
    reader: asyncio.StreamReader,
    writer: ByteSink,
    length: int | None,
    *,
    context: str,
) -> int:
    """Forward *length* bytes, or everything until close when *length* is None."""
    total = 0
    while length is None or total < length:
        read_size = BODY_READ_CHUNK if length is None else min(BODY_READ_CHUNK, length - total)
        chunk = await read_some(reader, read_size)
        if not chunk:
            if length is not None:
                msg = f'Incomplete HTTP {context}'
                raise ValueError(msg)
            break

        writer.write(chunk)
        await writer.drain()
        total += len(chunk)
    return total


async def _relay_chunks(reader: asyncio.StreamReader, writer: ByteSink) -> int:
    total = 0
    while True:
        size_line = await read_body_line(reader)
        size = chunk_size(size_line)
        writer.write(size_line)
        if size == 0:
            break

        total += await _forward_bytes(reader, writer, size, context='chunk body')
        terminator = await read_body_bytes(reader, 2, context='chunk body')
        if terminator != b'\r\n':
            msg = 'Invalid HTTP chunk terminator'
            raise ValueError(msg)
        writer.write(terminator)
        await writer.drain()

    # Trailers end with a blank line, which completes the response
    while True:
        trailer_line = await read_body_line(reader)
        check_trailer_line(trailer_line)
        writer.write(trailer_line)
        if trailer_line == b'\r\n':
            await writer.drain()
            return total


#
# Opaque tunnels
#


@dataclass(slots=True)
class StreamProgress:
    """Byte counts for a diagnostic stream, never its contents."""

    received: int = 0
    drained: int = 0
    stopped: str = ''


async def copy_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    log_entry: ProxyRequestLogEntry | None = None,
    started: float = 0.0,
    *,
    progress: StreamProgress | None = None,
) -> None:
    """Copy bytes one way until the reader closes, tallying them onto *log_entry*."""
    while True:
        data = await reader.read(BODY_READ_CHUNK)
        if not data:
            if progress is not None:
                progress.stopped = 'EOF'
            return
        if progress is not None:
            progress.received += len(data)
        writer.write(data)
        await writer.drain()
        if progress is not None:
            progress.drained += len(data)

        if log_entry is not None:
            log_entry['size'] = log_entry.get('size', 0) + len(data)
            log_entry['ms'] = round((time.time() - started) * 1000)


async def relay_upgraded_streams(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    upstream_reader: asyncio.StreamReader,
    upstream_writer: asyncio.StreamWriter,
) -> None:
    """Relay opaque bytes both ways after an HTTP/1 protocol upgrade, until either side ends."""
    tasks = (
        asyncio.create_task(copy_stream(client_reader, upstream_writer)),
        asyncio.create_task(copy_stream(upstream_reader, client_writer)),
    )
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        # A reset on either side is an ordinary end of the tunnel
        for task in done:
            try:
                task.result()
            except ConnectionError, OSError:
                pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
