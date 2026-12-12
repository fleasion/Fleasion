"""The compression Roblox assets arrive in: LZ4 blocks in RBXM chunks and Firefox session files, and the CDN's metadata headers, Zstandard frames and gzip wrappers.

The LZ4 functions work on raw LZ4 blocks, not the LZ4 frame format. `unwrap`
and `strip_metadata` take the data itself or an ``os.PathLike`` such as a
``pathlib.Path``, which Rust opens and reads itself, and can write their
result to an ``out`` path instead of returning it. Every function releases
the GIL, and every decompressor is bounded, by the size the data must have or
by a limit the caller gives.
"""

from os import PathLike
from typing import Final, overload

__all__ = [
    'MAX_ASSET_SIZE',
    'DecompressionError',
    'lz4_compress_block',
    'lz4_decompress_block',
    'lz4_decompress_size_prepended',
    'strip_metadata',
    'unwrap',
]

type _Path = str | PathLike[str]
type _Source = bytes | bytearray | PathLike[str]

MAX_ASSET_SIZE: Final[int]
"""The largest an asset may decompress to by default, 1 GiB."""

class DecompressionError(ValueError):
    """Compressed data is malformed, or decompresses to the wrong size or past the limit."""

def lz4_compress_block(data: bytes) -> bytes:
    """Compress data into one LZ4 block, without a size prefix.

    Parameters
    ----------
    data
        The bytes to compress.

    Returns
    -------
    bytes
        The block, as an RBXM chunk stores it.
    """

def lz4_decompress_block(block: bytes, uncompressed_size: int) -> bytes:
    """Decompress an LZ4 block that must decompress to an exact size.

    Parameters
    ----------
    block
        The compressed block, without a size prefix.
    uncompressed_size
        The size the block must decompress to, such as an RBXM chunk header
        declares.

    Returns
    -------
    bytes
        `uncompressed_size` bytes.

    Raises
    ------
    DecompressionError
        If the block is malformed or decompresses to any other size.
    """

def lz4_decompress_size_prepended(data: bytes, *, max_size: int) -> bytes:
    """Decompress an LZ4 block that follows its 4-byte little-endian size.

    This is the layout `lz4.block.compress` writes by default, and the one
    Firefox session files use after their own magic.

    Parameters
    ----------
    data
        The size prefix, then the compressed block.
    max_size
        The largest size accepted, checked before decompressing.

    Returns
    -------
    bytes
        The decompressed data.

    Raises
    ------
    DecompressionError
        If the block is malformed, decompresses to another size than its
        prefix gives, or the prefix gives more than `max_size`.
    """

@overload
def unwrap(source: _Source, *, max_size: int = ..., out: None = None) -> bytes:
    """Get the payload of an asset as Roblox delivers it.

    A CDN metadata header, then a Zstandard frame, then a gzip wrapper are
    removed, each only if present; data with none of them is returned as it
    is.

    Parameters
    ----------
    source
        The asset, as data or a path.
    max_size
        The largest size each decompression may produce, by default
        `MAX_ASSET_SIZE`.
    out
        A path to write the payload to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The payload, or None once it is written to `out`.

    Raises
    ------
    OSError
        If the path can't be read or `out` can't be written.
    DecompressionError
        If a wrapper is malformed or decompresses past `max_size`.
    """

@overload
def unwrap(source: _Source, *, max_size: int = ..., out: _Path) -> None: ...
@overload
def strip_metadata(source: _Source, *, out: None = None) -> bytes:
    """Remove the metadata header Roblox's CDN cache puts before an asset.

    The payload stays compressed if it was. Data without a header is returned
    as it is.

    Parameters
    ----------
    source
        The asset, as data or a path.
    out
        A path to write the payload to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The data from the payload on, or None once it is written to `out`.

    Raises
    ------
    OSError
        If the path can't be read or `out` can't be written.
    """

@overload
def strip_metadata(source: _Source, *, out: _Path) -> None: ...
