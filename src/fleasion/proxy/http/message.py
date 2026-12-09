"""Parsed HTTP/1 messages that keep the exact bytes they were read from."""

from __future__ import annotations

from dataclasses import dataclass

type Headers = dict[bytes, bytes]
"""Header names lowercased, mapped to their stripped values."""


@dataclass(frozen=True, slots=True)
class HttpHead:
    """A start line and header block.

    Attributes
    ----------
    first_line : bytes
        The request or status line without its line ending.
    headers : Headers
        Lowercase header names mapped to stripped values.
    wire : bytes
        The header block exactly as it arrived, terminating blank line included.
    """

    first_line: bytes
    headers: Headers
    wire: bytes


@dataclass(frozen=True, slots=True)
class HttpBody:
    """A message body in both its framed and its decoded form.

    Attributes
    ----------
    wire : bytes
        The body exactly as it arrived, chunk framing included.
    payload : bytes
        The dechunked body, still carrying any content encoding.
    was_chunked : bool
        Whether the body used chunked transfer encoding.
    has_trailers : bool
        Whether trailer fields followed the last chunk.
    """

    wire: bytes
    payload: bytes
    was_chunked: bool
    has_trailers: bool = False


EMPTY_BODY = HttpBody(wire=b'', payload=b'', was_chunked=False)


def parse_status_code(status_line: bytes) -> int:
    """Return the numeric status of a response line, or 0 when it has none."""
    try:
        return int(status_line.split(b' ', 2)[1])
    except IndexError, ValueError:
        return 0


def keep_alive(first_line: bytes, headers: Headers) -> bool:
    """Whether the connection stays open after this message."""
    connection = headers.get(b'connection', b'').lower()
    if b'close' in connection:
        return False

    # HTTP/1.0 closes by default unless the peer asked otherwise
    return not (b'http/1.0' in first_line.lower() and b'keep-alive' not in connection)


def request_target(first_line: bytes) -> tuple[str, str]:
    """Split a request line into its method and target."""
    parts = first_line.split(b' ', 2)
    method = parts[0].decode('ascii', errors='replace') if parts else ''
    path = parts[1].decode('ascii', errors='replace') if len(parts) > 1 else '/'
    return method, path


def with_target(first_line: bytes, target: str) -> bytes:
    """Return a request line pointing at *target*, or the original if it has no version."""
    parts = first_line.split(b' ', 2)
    if len(parts) != 3:
        return first_line
    return b' '.join((parts[0], target.encode('ascii', errors='replace'), parts[2]))


def host_header(headers: Headers) -> str:
    """Return the normalized Host header without its port."""
    return (
        headers.get(b'host', b'')
        .decode('ascii', errors='replace')
        .strip()
        .lower()
        .split(':', 1)[0]
        .rstrip('.')
    )
