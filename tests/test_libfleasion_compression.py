"""Check libfleasion's LZ4 functions, which replaced cramjam."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

import pytest
from libfleasion.compression import (
    DecompressionError,
    lz4_compress_block,
    lz4_decompress_block,
    lz4_decompress_size_prepended,
)

from tests.asset_corpus import AssetKind, corpus_assets

if TYPE_CHECKING:
    from collections.abc import Iterator

TEXT = b'Fleasion Fleasion Fleasion Fleasion caches Roblox assets.'

# liblz4's block for TEXT, as cramjam wrote it
LIBLZ4_BLOCK = bytes.fromhex(
    '9f466c656173696f6e200900 08f00663616368657320526f626c6f782061737365 74732e'.replace(' ', '')
)

RBXM_MAGIC = b'<roblox!\x89\xff\x0d\x0a\x1a\x0a'
RBXM_HEADER_SIZE = 32
CHUNK_HEADER_SIZE = 16


def test_reads_liblz4_blocks() -> None:
    assert lz4_decompress_block(LIBLZ4_BLOCK, len(TEXT)) == TEXT
    prefixed = len(TEXT).to_bytes(4, 'little') + LIBLZ4_BLOCK
    assert lz4_decompress_size_prepended(prefixed, max_size=len(TEXT)) == TEXT


@pytest.mark.parametrize('data', [b'', b'x', TEXT, TEXT * 500, bytes(range(256)) * 40])
def test_round_trips(data: bytes) -> None:
    block = lz4_compress_block(data)
    assert isinstance(block, bytes)
    assert lz4_decompress_block(block, len(data)) == data


def test_requires_the_exact_size() -> None:
    for size in (len(TEXT) - 1, len(TEXT) + 1, 10**12):
        with pytest.raises(DecompressionError):
            lz4_decompress_block(LIBLZ4_BLOCK, size)


def test_size_prefix_is_bounded() -> None:
    prefixed = len(TEXT).to_bytes(4, 'little') + LIBLZ4_BLOCK
    with pytest.raises(DecompressionError, match='past'):
        lz4_decompress_size_prepended(prefixed, max_size=len(TEXT) - 1)
    with pytest.raises(DecompressionError):
        lz4_decompress_size_prepended(b'\x01', max_size=1024)


def test_errors_are_value_errors() -> None:
    # Callers that caught cramjam's errors as ValueError keep working
    assert issubclass(DecompressionError, ValueError)
    assert DecompressionError.__module__ == 'libfleasion.compression'


def _lz4_chunks(data: bytes) -> Iterator[tuple[bytes, int]]:
    """Each LZ4-compressed chunk of a binary RBXM, with its declared size."""
    offset = RBXM_HEADER_SIZE
    while offset + CHUNK_HEADER_SIZE <= len(data):
        name = data[offset : offset + 4]
        compressed, uncompressed = struct.unpack_from('<II', data, offset + 4)
        offset += CHUNK_HEADER_SIZE
        stored = compressed or uncompressed
        payload = data[offset : offset + stored]
        offset += stored
        if compressed and not payload.startswith(b'\x28\xb5\x2f\xfd'):
            yield payload, uncompressed
        if name == b'END\0':
            return


def test_corpus_rbxm_chunks() -> None:
    checked = 0
    for asset in corpus_assets(AssetKind.RBXM):
        assert asset.data.startswith(RBXM_MAGIC), asset
        for block, size in _lz4_chunks(asset.data):
            data = lz4_decompress_block(block, size)
            assert lz4_decompress_block(lz4_compress_block(data), size) == data, asset
            checked += 1
    assert checked
