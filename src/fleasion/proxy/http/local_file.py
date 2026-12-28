"""Serve replacement files from disk as complete HTTP responses, ranges included."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import stat
import struct
from pathlib import Path
from typing import TYPE_CHECKING

lazy from fleasion.cache import conversions
lazy from libfleasion import compression, rbx

from .responses import local_response

if TYPE_CHECKING:
    from typing import BinaryIO

log = logging.getLogger(__name__)

# Files at least this large are read only as far as the requested range
_FAST_PATH_MIN_SIZE = 256 * 1024

# Starts the CDN metadata header some saved assets still carry
_METADATA_MAGIC = b'RBXH'

# Longer Range headers are multipart or malformed, so the whole file is served
_MAX_RANGE_HEADER = 128

_RANGE_RE = re.compile(rb'bytes=(\d*)-(\d*)', re.IGNORECASE)

_CONTENT_TYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.webp': 'image/webp',
    '.ogg': 'audio/ogg',
    '.mp3': 'audio/mpeg',
    '.wav': 'audio/wav',
    '.rbxm': 'application/octet-stream',
    '.rbxmx': 'application/xml',
    '.mesh': 'application/octet-stream',
}

_NOT_FOUND = b'HTTP/1.1 404 Not Found\r\ncontent-length: 0\r\nconnection: keep-alive\r\n\r\n'

_OBJ_CONVERSION_ERRORS = (
    AttributeError,
    ImportError,
    IndexError,
    OSError,
    OverflowError,
    ValueError,
    struct.error,
)


def _served_path(local_path: str) -> Path:
    """Return the file actually sent for *local_path*, converting OBJ models to meshes."""
    path = Path(local_path)
    if path.suffix.lower() != '.obj':
        return path
    try:
        return conversions.mesh_from_obj(path)
    except _OBJ_CONVERSION_ERRORS as exc:
        log.debug('OBJ->mesh conversion failed: %s', exc)
        return path


_DOCUMENT_SUFFIXES = frozenset({'', '.bin'})
"""Replacement file suffixes that may be a Roblox document behind some other header."""


def _payload(path: Path, content: bytes) -> bytes:
    """Return what a replacement serves: its payload after any CDN metadata header.

    A ``.bin`` or extensionless file may also be a Roblox document saved
    behind a header ``strip_metadata`` does not know, which is dropped too.
    """
    content = compression.strip_metadata(content)
    if path.suffix.lower() in _DOCUMENT_SUFFIXES:
        content = rbx.strip_prefix(content)
    return content


def read_local_bytes(local_path: str) -> bytes:
    """Read the bytes a replacement serves, for the cache scraper."""
    path = Path(local_path)
    if path.suffix.lower() == '.obj':
        with contextlib.suppress(Exception):
            path = conversions.mesh_from_obj(path)
    try:
        return _payload(path, path.read_bytes())
    except FileNotFoundError:
        return b''
    except OSError as exc:
        log.warning(f'Could not read replacement {path.name}: {exc}')
        return b''


#
# Ranges
#


def _range_match(range_header: bytes) -> re.Match[bytes] | None:
    """Match a single satisfiable-looking byte range, ignoring multipart ranges."""
    match = _RANGE_RE.fullmatch(range_header.strip())
    if match is None or not (match[1] or match[2]):
        return None
    return match


def _range_bounds(match: re.Match[bytes], total: int) -> tuple[int, int] | None:
    start_text, end_text = match.groups()
    start = int(start_text) if start_text else 0
    end = int(end_text) if end_text else total - 1

    # A suffix range such as bytes=-500 counts back from the end
    if not start_text:
        suffix = int(end_text)
        start = max(0, total - suffix) if suffix else total
        end = total - 1

    if total == 0 or start >= total or end < start:
        return None
    return start, min(end, total - 1)


def _range_unsatisfiable(total: int) -> bytes:
    return (
        'HTTP/1.1 416 Range Not Satisfiable\r\n'
        f'Content-Range: bytes */{total}\r\n'
        'Content-Length: 0\r\nAccept-Ranges: bytes\r\n'
        'Connection: keep-alive\r\n\r\n'
    ).encode('ascii')


def _has_metadata_header(source: BinaryIO) -> bool:
    """Whether the file is served without its first bytes, so its own size and offsets are off."""
    return source.read(len(_METADATA_MAGIC)) == _METADATA_MAGIC


def _same_version(before: os.stat_result, after: os.stat_result) -> bool:
    return before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns


def _serve_range_from_disk(
    path: Path, range_header: bytes, content_type: str, max_bytes: int | None
) -> bytes | None:
    """Read only the requested range of a large regular file.

    Returns None whenever the slow path must decide instead, including when
    the file changes while it is being read.
    """
    match = _range_match(range_header)
    if match is None:
        return None

    with path.open('rb') as source:
        info = os.fstat(source.fileno())

        # Small virtual files can report a regular-file mode with a fabricated size
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size < _FAST_PATH_MIN_SIZE
            or (max_bytes is not None and info.st_size > max_bytes)
            or _has_metadata_header(source)
        ):
            return None

        total = info.st_size
        bounds = _range_bounds(match, total)
        if bounds is None:
            unchanged = _same_version(info, os.fstat(source.fileno()))
            return _range_unsatisfiable(total) if unchanged else None

        start, end = bounds
        try:
            source.seek(start)
        except OSError:
            return None
        content = source.read(end - start + 1)
        if len(content) != end - start + 1 or not _same_version(info, os.fstat(source.fileno())):
            return None

    return (
        f'HTTP/1.1 206 Partial Content\r\nContent-Type: {content_type}\r\n'
        f'Content-Range: bytes {start}-{end}/{total}\r\nAccept-Ranges: bytes\r\n'
        f'Content-Length: {len(content)}\r\nConnection: keep-alive\r\n\r\n'
    ).encode('ascii') + content


#
# Whole files
#


def _head_of_large_file(path: Path, content_type: str, max_bytes: int | None) -> bytes | None:
    """Answer a HEAD for a large file from its metadata alone."""
    with path.open('rb') as source:
        info = os.fstat(source.fileno())
        if not (
            stat.S_ISREG(info.st_mode)
            and (max_bytes is None or info.st_size <= max_bytes)
            and info.st_size >= _FAST_PATH_MIN_SIZE
            and not _has_metadata_header(source)
            and _same_version(info, os.fstat(source.fileno()))
        ):
            return None
    return (
        f'HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\n'
        f'Accept-Ranges: bytes\r\nContent-Length: {info.st_size}\r\n'
        'Connection: keep-alive\r\n\r\n'
    ).encode('ascii')


def _serve_large_file(
    path: Path, range_header: bytes | None, content_type: str, max_bytes: int | None
) -> bytes | None:
    """Answer a HEAD or a single range without reading the whole file, if possible."""
    if range_header is None:
        return _head_of_large_file(path, content_type, max_bytes)
    return _serve_range_from_disk(path, range_header, content_type, max_bytes)


def _read_bounded(path: Path, max_bytes: int | None) -> bytes | None:
    """Read the whole file, or None when it is larger than *max_bytes*."""
    if max_bytes is None:
        return path.read_bytes()
    with path.open('rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            return None
        content = source.read(max_bytes + 1)
    return content if len(content) <= max_bytes else None


def serve_local_file(  # ruff: ignore[too-many-return-statements]
    local_path: str,
    range_header: bytes | None = None,
    if_range: bytes | None = None,
    head_only: bool = False,
    max_bytes: int | None = None,
) -> bytes:
    """Build the complete response for a replacement file on disk.

    Parameters
    ----------
    local_path : str
        The replacement file. OBJ models are served as converted meshes.
    range_header : bytes | None
        The request's Range header. Only a single byte range is honored.
    if_range : bytes | None
        The request's If-Range header. Any value makes the whole file be served.
    head_only : bool
        Omit the body, as for a HEAD request.
    max_bytes : int | None
        Answer 413 for files larger than this.
    """
    path = _served_path(local_path)
    try:
        path_info = path.stat()
    except OSError, ValueError:
        return _NOT_FOUND
    if max_bytes is not None and (
        not stat.S_ISREG(path_info.st_mode) or path_info.st_size > max_bytes
    ):
        return local_response(413)

    # Large files skip the full read when a HEAD or a single range is enough
    extension = path.suffix.lower()
    content_type = _CONTENT_TYPES.get(extension, 'application/octet-stream')
    honors_range = range_header is not None and if_range is None
    fast_path = (
        extension not in {'', '.bin'}
        and stat.S_ISREG(path_info.st_mode)
        and path_info.st_size >= _FAST_PATH_MIN_SIZE
    )
    single_range = (
        range_header is not None and honors_range and len(range_header) <= _MAX_RANGE_HEADER
    )
    response = None
    content = None
    try:
        if fast_path and (single_range or (head_only and range_header is None)):
            response = _serve_large_file(path, range_header, content_type, max_bytes)
        if response is None:
            content = _read_bounded(path, max_bytes)
    except OSError as exc:
        # A folder, or a file the user or another program locked
        log.warning(f'Could not read replacement {path.name}: {exc}')
        return _NOT_FOUND
    if response is not None:
        return response.partition(b'\r\n\r\n')[0] + b'\r\n\r\n' if head_only else response
    if content is None:
        return local_response(413)
    content = _payload(path, content)

    # Slice the stripped content when a single range was requested
    status = '200 OK'
    content_range = ''
    if range_header is not None and single_range:
        match = _range_match(range_header)
        if match is not None:
            total = len(content)
            bounds = _range_bounds(match, total)
            if bounds is None:
                return _range_unsatisfiable(total)
            start, end = bounds
            content_range = f'Content-Range: bytes {start}-{end}/{total}\r\n'
            content = content[start : end + 1]
            status = '206 Partial Content'

    header = (
        f'HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\n'
        f'{content_range}Accept-Ranges: bytes\r\n'
        f'Content-Length: {len(content)}\r\nConnection: keep-alive\r\n\r\n'
    ).encode('ascii')
    return header if head_only else header + content
