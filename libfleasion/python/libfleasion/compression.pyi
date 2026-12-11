"""The compression Roblox assets arrive in: LZ4 blocks for now, as RBXM chunks and Firefox session files store them.

These are raw LZ4 blocks, not the LZ4 frame format. Every function releases
the GIL, and every decompressor is bounded, by the size the data must have or
by a limit the caller gives.
"""

__all__ = [
    'DecompressionError',
    'lz4_compress_block',
    'lz4_decompress_block',
    'lz4_decompress_size_prepended',
]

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
