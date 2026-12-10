"""Content-encoding helpers for the bodies Fleasion has to read or rewrite.

Unmodified bodies are always forwarded in their original encoding. These
helpers only run when a feature needs to look inside one.
"""

from __future__ import annotations

import gzip
import re
import zlib
from typing import TYPE_CHECKING
lazy from compression.zstd import ZstdDict, compress as zstd_compress

lazy from fleasion.utils.formats.zstd import ZSTD_MAGIC, ZstdError, zstd_decompress_frame

if TYPE_CHECKING:
    from collections.abc import Callable

    from .message import Headers

GZIP_MAGIC = b'\x1f\x8b'

# Largest body the proxy will inflate from a zstd payload
ZSTD_MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024

_DCZ_DICTIONARY_PATH_RE = re.compile(r'/([0-9a-f]{64})\.dcz(?:$|[?])', re.IGNORECASE)


def _zstd_or[T](operation: Callable[[], T], fallback: T) -> T:
    try:
        return operation()
    except TypeError, ValueError, ZstdError:
        return fallback


def decompress_zstd(body: bytes, dictionary: bytes | None = None) -> bytes:
    """Inflate one zstd frame, bounded by ``ZSTD_MAX_DECOMPRESSED_BYTES``."""
    return zstd_decompress_frame(
        body, max_size=ZSTD_MAX_DECOMPRESSED_BYTES, raw_dictionary=dictionary
    )


def decompress_body(body: bytes, headers: Headers) -> bytes:
    """Decode a gzip or zstd body, returning it unchanged when it is neither or is corrupt."""
    if not body:
        return body

    # Trust the magic bytes too, since some responses omit the header
    encoding = headers.get(b'content-encoding', b'').lower()
    if encoding == b'gzip' or body[:2] == GZIP_MAGIC:
        try:
            return gzip.decompress(body)
        except EOFError, OSError, zlib.error:
            return body
    if encoding == b'zstd' or body[:4] == ZSTD_MAGIC:
        return _zstd_or(lambda: decompress_zstd(body), body)
    return body


#
# Shared-dictionary compression (dcz)
#


def dcz_dictionary_sha256(path: str) -> str | None:
    """Return the Roblox compression-dictionary hash named by a ``.dcz`` URL."""
    match = _DCZ_DICTIONARY_PATH_RE.search(path or '')
    return match.group(1).lower() if match else None


def decompress_dcz(body: bytes, dictionary: bytes) -> bytes | None:
    """Decode a Roblox ``dcz`` payload with its shared dictionary."""
    return _zstd_or(lambda: decompress_zstd(body, dictionary), None)


def compress_dcz(body: bytes, dictionary: bytes) -> bytes | None:
    """Encode a rewritten ClientSettings body with the client's ``dcz`` dictionary."""
    zstd_dict = ZstdDict(dictionary, is_raw=True)
    return _zstd_or(lambda: zstd_compress(body, zstd_dict=zstd_dict), None)
