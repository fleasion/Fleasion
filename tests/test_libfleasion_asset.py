"""Check libfleasion.asset's bindings, and compression's unwrap and strip_metadata."""

from __future__ import annotations

import gzip
import random
import struct
from typing import TYPE_CHECKING

import pytest
from libfleasion import compression, rbx
from libfleasion.asset import AssetKind, classify

if TYPE_CHECKING:
    from pathlib import Path

PNG = b'\x89PNG\r\n\x1a\n' + bytes(24)
RBXM = b'<roblox!\x89\xff\r\n\x1a\n' + bytes(24)
TEXTURE_PACK = b'<roblox><texturepack_version>2</texturepack_version><color>1</color></roblox>'


@pytest.mark.parametrize(
    ('data', 'kind', 'extension'),
    [
        (PNG, AssetKind.PNG, '.png'),
        (RBXM, AssetKind.RBXM, '.rbxm'),
        (TEXTURE_PACK, AssetKind.TEXTURE_PACK, '.xml'),
        (b'{"a": [1, 2]}', AssetKind.JSON, '.json'),
        (b'plain bytes', AssetKind.UNKNOWN, '.bin'),
    ],
)
def test_kinds_have_names_and_extensions(data: bytes, kind: AssetKind, extension: str) -> None:
    assert classify(data) == kind
    assert kind.extension == extension
    assert str(kind) == str(kind).lower()


def test_wrapped_assets_classify_by_their_payload(tmp_path: Path) -> None:
    wrapped = gzip.compress(RBXM)
    assert classify(b'RBXH\x00\x00metadata' + RBXM) == AssetKind.RBXM
    assert classify(wrapped) == AssetKind.RBXM
    assert classify(wrapped, unwrap=False) == AssetKind.GZIP

    path = tmp_path / 'asset'
    path.write_bytes(wrapped)
    assert classify(path) == AssetKind.RBXM
    assert classify(tmp_path / 'missing') == AssetKind.UNKNOWN


def test_large_assets_classify_without_unwrapping(tmp_path: Path) -> None:
    document = rbx.Document()
    workspace = document.create('Workspace')

    # Too random to compress, so the instances start past the first 64 KiB
    noise = random.Random(1).randbytes(200_000)
    workspace.set_property('Data', noise, format=rbx.Format.SharedString)
    place = document.to_rbxm()
    listing = b'[' + b'1,' * 60_000 + b'1]'

    path = tmp_path / 'asset'
    for data, kind in ((place, AssetKind.RBXL), (listing, AssetKind.JSON)):
        path.write_bytes(data)
        assert classify(data, unwrap=False) == kind
        assert classify(path, unwrap=False) == kind


def test_predicates_group_kinds() -> None:
    assert AssetKind.PNG.is_image
    assert AssetKind.KTX2.is_texture
    assert AssetKind.KTX2.is_image
    assert not AssetKind.PNG.is_texture
    assert AssetKind.OGG.is_audio
    assert AssetKind.OTF.is_font
    assert AssetKind.RBXMX.is_document
    assert not AssetKind.TEXTURE_PACK.is_document


def test_unwrap_removes_metadata_and_compression(tmp_path: Path) -> None:
    wrapped = gzip.compress(RBXM)
    assert compression.unwrap(b'RBXH\x00\x00metadata' + RBXM) == RBXM
    assert compression.unwrap(wrapped) == RBXM
    assert compression.unwrap(RBXM) == RBXM

    out = tmp_path / 'nested' / 'asset.rbxm'
    assert compression.unwrap(wrapped, out=out) is None
    assert out.read_bytes() == RBXM
    with pytest.raises(compression.DecompressionError):
        compression.unwrap(gzip.compress(bytes(4096)), max_size=1024)


def test_strip_metadata_keeps_compression() -> None:
    inner = gzip.compress(RBXM)
    assert compression.strip_metadata(b'RBXH\x00\x00metadata' + RBXM) == RBXM
    assert compression.strip_metadata(inner) == inner
    assert compression.strip_metadata(b'prefix' + RBXM) == b'prefix' + RBXM


def test_strip_metadata_goes_by_the_headers_own_sizes() -> None:
    # A song's tag can hold a picture, whose start isn't the payload's
    song = b'ID3\x04 \xff\xd8\xff\xe0 cover, then sound'
    link = b'https://example/asset'
    headers = b'content-type: audio/mpeg\r\n'
    start = struct.pack('<4sII', b'RBXH', 1, len(link)) + link + b'\x01'
    sizes = struct.pack('<6I', 200, len(headers), 0, len(song), 0, 0)
    assert compression.strip_metadata(start + sizes + headers + song) == song
