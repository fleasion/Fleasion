"""Strict HTTP/1 readers that fail closed on ambiguous framing.

Every reader keeps the wire bytes next to the parsed values, so a message
nothing changed can be forwarded byte for byte.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

from .message import EMPTY_BODY, HttpBody, HttpHead

if TYPE_CHECKING:
    from .message import Headers

# A client that sends nothing for this long between header lines is dropped
HEADER_IDLE_TIMEOUT = 15.0
MAX_HEADER_BLOCK = 1024 * 1024

# Body reads stall out per read, not per body, so slow large downloads survive
BODY_IDLE_TIMEOUT = 30.0
BODY_READ_CHUNK = 64 * 1024

_CHUNK_SIZE_RE = re.compile(rb'[0-9a-fA-F]+')
_CONTENT_LENGTH_RE = re.compile(rb'[0-9]+')


#
# Header blocks
#


async def read_head(reader: asyncio.StreamReader) -> HttpHead | None:
    """Read one header block.

    Returns None when the peer closes or idles before sending anything, and
    raises ``ValueError`` for a block that is truncated or malformed.
    """
    raw = await _read_header_lines(reader)
    if raw is None:
        return None

    lines = raw.splitlines()
    if not lines:
        return None

    headers = _parse_header_lines(lines[1:])
    return HttpHead(first_line=lines[0].rstrip(b'\r\n'), headers=headers, wire=raw)


def _truncated_header() -> ValueError:
    return ValueError('Incomplete HTTP header block')


async def _read_header_lines(reader: asyncio.StreamReader) -> bytes | None:
    raw = bytearray()
    try:
        complete = await _collect_header_lines(reader, raw)
    except TimeoutError as exc:
        if raw:
            raise _truncated_header() from exc
        return None
    return bytes(raw) if complete else None


async def _collect_header_lines(reader: asyncio.StreamReader, raw: bytearray) -> bool:
    """Append lines to *raw* through the blank line, or return False on a clean close."""
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(None) as deadline:
        while True:
            deadline.reschedule(loop.time() + HEADER_IDLE_TIMEOUT)

            # A connection that ends between messages is a normal close
            try:
                line = await reader.readline()
            except (ConnectionError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
                if raw:
                    raise _truncated_header() from exc
                return False
            if not line:
                if raw:
                    raise _truncated_header()
                return False

            raw += line
            if len(raw) > MAX_HEADER_BLOCK:
                msg = 'HTTP header block too large'
                raise ValueError(msg)
            if line in {b'\r\n', b'\n'}:
                return True


def _parse_header_lines(lines: list[bytes]) -> Headers:
    headers: Headers = {}
    for line in lines:
        stripped = line.rstrip(b'\r\n')
        if not stripped:
            continue

        # Obsolete line folding and nameless lines are request smuggling vectors
        if stripped.startswith((b' ', b'\t')) or b':' not in stripped:
            msg = 'Malformed HTTP header line'
            raise ValueError(msg)
        raw_name, _, value = stripped.partition(b':')
        name = raw_name.strip().lower()
        if not name or name != raw_name.lower():
            msg = 'Malformed HTTP header name'
            raise ValueError(msg)

        if name in {b'content-length', b'transfer-encoding'} and name in headers:
            msg = f'Duplicate HTTP framing header: {name.decode("ascii")}'
            raise ValueError(msg)
        headers[name] = value.strip()

    if b'content-length' in headers and b'transfer-encoding' in headers:
        msg = 'Conflicting HTTP framing headers'
        raise ValueError(msg)
    return headers


#
# Body framing
#


def body_framing(headers: Headers) -> tuple[bool, int | None]:
    """Validate a message's framing headers.

    Returns
    -------
    tuple[bool, int | None]
        Whether the body is chunked, and its declared length if it has one.
    """
    transfer_encoding = headers.get(b'transfer-encoding')
    content_length = headers.get(b'content-length')
    if transfer_encoding is not None and content_length is not None:
        msg = 'Conflicting HTTP framing headers'
        raise ValueError(msg)

    if transfer_encoding is not None:
        if transfer_encoding.strip().lower() != b'chunked':
            msg = 'Unsupported HTTP transfer-encoding'
            raise ValueError(msg)
        return True, None

    if content_length is not None:
        if _CONTENT_LENGTH_RE.fullmatch(content_length) is None:
            msg = 'Invalid HTTP content-length'
            raise ValueError(msg)
        return False, int(content_length)
    return False, None


def chunk_size(size_line: bytes) -> int:
    """Parse a chunk-size line, ignoring chunk extensions."""
    if not size_line.endswith(b'\r\n'):
        msg = 'Incomplete HTTP chunk size line'
        raise ValueError(msg)
    size_text = size_line[:-2].split(b';', 1)[0]
    if not size_text or _CHUNK_SIZE_RE.fullmatch(size_text) is None:
        msg = 'Invalid HTTP chunk size'
        raise ValueError(msg)
    return int(size_text, 16)


def check_trailer_line(line: bytes) -> None:
    """Reject a truncated or malformed trailer line."""
    if not line.endswith(b'\r\n'):
        msg = 'Incomplete HTTP chunk trailers'
        raise ValueError(msg)
    if line != b'\r\n' and (b':' not in line or line.startswith((b' ', b'\t'))):
        msg = 'Malformed HTTP chunk trailer'
        raise ValueError(msg)


async def read_some(reader: asyncio.StreamReader, size: int) -> bytes:
    """Read up to *size* body bytes, raising ``TimeoutError`` when the peer stalls."""
    try:
        async with asyncio.timeout(BODY_IDLE_TIMEOUT):
            return await reader.read(size)
    except TimeoutError as exc:
        msg = 'HTTP body read stalled'
        raise TimeoutError(msg) from exc


async def read_body_line(reader: asyncio.StreamReader) -> bytes:
    """Read one framing line of a body."""
    try:
        async with asyncio.timeout(BODY_IDLE_TIMEOUT):
            return await reader.readline()
    except TimeoutError as exc:
        msg = 'HTTP body read stalled'
        raise TimeoutError(msg) from exc


async def read_body_bytes(reader: asyncio.StreamReader, length: int, *, context: str) -> bytes:
    """Read exactly *length* body bytes, raising ``ValueError`` if the peer stops early."""
    body = bytearray()
    while len(body) < length:
        chunk = await read_some(reader, min(length - len(body), BODY_READ_CHUNK))
        if not chunk:
            msg = f'Incomplete HTTP {context}'
            raise ValueError(msg)

        # Skip the copy when one read returned the whole body
        if not body and len(chunk) == length:
            return chunk
        body += chunk
    return bytes(body)


async def read_body_to_eof(reader: asyncio.StreamReader) -> bytes:
    """Read a close-delimited body."""
    body = bytearray()
    while True:
        chunk = await read_some(reader, BODY_READ_CHUNK)
        if not chunk:
            return bytes(body)
        body += chunk


async def read_body(reader: asyncio.StreamReader, headers: Headers) -> HttpBody:
    """Read a complete body declared by Content-Length or chunked encoding.

    A message with neither header has no body here. Responses delimited by
    connection close are read separately with ``read_body_to_eof``.
    """
    chunked, length = body_framing(headers)
    if chunked:
        return await _read_chunked_body(reader)
    if not length:
        return EMPTY_BODY

    body = await read_body_bytes(reader, length, context='content-length body')
    return HttpBody(wire=body, payload=body, was_chunked=False)


async def _read_chunked_body(reader: asyncio.StreamReader) -> HttpBody:
    wire = bytearray()
    payload = bytearray()
    while True:
        size_line = await read_body_line(reader)
        size = chunk_size(size_line)
        wire += size_line
        if size == 0:
            break

        chunk = await read_body_bytes(reader, size, context='chunk body')
        terminator = await read_body_bytes(reader, 2, context='chunk body')
        if terminator != b'\r\n':
            msg = 'Invalid HTTP chunk terminator'
            raise ValueError(msg)
        wire += chunk
        wire += terminator
        payload += chunk

    # The last chunk is followed by optional trailers and a blank line
    has_trailers = False
    while True:
        trailer_line = await read_body_line(reader)
        check_trailer_line(trailer_line)
        wire += trailer_line
        if trailer_line == b'\r\n':
            break
        has_trailers = True

    return HttpBody(
        wire=bytes(wire),
        payload=bytes(payload),
        was_chunked=True,
        has_trailers=has_trailers,
    )


#
# Whole messages
#


async def parse_message(raw: bytes) -> tuple[HttpHead, HttpBody] | None:
    """Parse a complete message held in memory, such as an edited Proxy tab entry.

    A body that cannot be framed comes back empty instead of raising.
    """
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()

    head = await read_head(reader)
    if head is None:
        return None
    try:
        body = await read_body(reader, head.headers)
    except ConnectionError, OSError, RuntimeError, ValueError:
        body = EMPTY_BODY
    return head, body


async def send_and_read_response(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    request: bytes,
) -> tuple[HttpHead, HttpBody] | None:
    """Send one request on an open connection and read its whole response."""
    writer.write(request)
    await writer.drain()

    head = await asyncio.wait_for(read_head(reader), timeout=HEADER_IDLE_TIMEOUT)
    if head is None:
        return None
    return head, await read_body(reader, head.headers)
