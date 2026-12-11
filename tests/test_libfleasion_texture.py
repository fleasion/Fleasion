"""Check libfleasion.texture's bindings, which replaced Fleasion's Python texture tools.

How each function matches the Python tools bit for bit was checked against
them before they moved to legacy/; the tests for each tool's behaviour are in
test_ktx_to_png.py, test_rgba_ktx2.py and test_orm_compositor.py.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest
from libfleasion import texture
from PIL import Image

from tests.asset_corpus import AssetKind, corpus_assets

if TYPE_CHECKING:
    from pathlib import Path


def test_errors_are_value_errors() -> None:
    assert issubclass(texture.TextureError, ValueError)
    assert texture.TextureError.__module__ == 'libfleasion.texture'
    with pytest.raises(texture.TextureError, match='not a KTX'):
        texture.decode_ktx(b'plain bytes')
    assert texture.decode_texture_slot(b'plain bytes') is None


def test_magic_constants() -> None:
    assert texture.KTX1_MAGIC == b'\xabKTX 11\xbb\r\n\x1a\n'
    assert texture.KTX2_MAGIC == b'\xabKTX 20\xbb\r\n\x1a\n'


def test_libktx_refuses_a_missing_library(tmp_path: Path) -> None:
    with pytest.raises(OSError, match='cannot load libktx'):
        texture.Libktx(tmp_path / 'missing.dll')


def test_rgba8_files_round_trip() -> None:
    rgba = bytes(range(48))
    levels = texture.rgba8_mip_chain(rgba, 4, 3, mipmap_mode='normal')
    data = texture.encode_rgba8_ktx2(levels, 4, 3)
    assert texture.read_rgba8_ktx2_levels(data) == (levels, 4, 3)
    assert texture.decode_ktx(data) == (rgba, 4, 3)
    assert texture.decode_texture_slot(b'WRAP' + data) == (rgba, 4, 3)


def test_png_encoding() -> None:
    rgba = bytes(range(24))
    png = texture.encode_png(rgba, 3, 2)
    with Image.open(io.BytesIO(png)) as image:
        assert image.mode == 'RGBA'
        assert image.size == (3, 2)
        assert image.tobytes() == rgba


def test_arguments_are_checked() -> None:
    with pytest.raises(ValueError, match='mipmap mode'):
        texture.rgba8_mip_chain(bytes(4), 1, 1, mipmap_mode='sharp')  # pyright: ignore[reportArgumentType]
    with pytest.raises(texture.TextureError, match='size mismatch'):
        texture.rgba8_mip_chain(bytes(5), 1, 1)
    with pytest.raises(texture.TextureError):
        texture.resize_gray8(bytes(6), 2, 2, 1, 1)
    with pytest.raises(texture.TextureError, match='empty'):
        texture.resize_rgba8(bytes(16), 2, 2, 0, 1)
    with pytest.raises(texture.TextureError, match='non-negative'):
        texture.orm_mip_chain(bytes(16), 2, 2, roughness_variance_scale=-1.0)
    with pytest.raises(texture.TextureError, match='size mismatch'):
        texture.orm_mip_chain(bytes(16), 2, 2, normal_rgba=bytes(4))


def test_corpus_textures_decode() -> None:
    for asset in corpus_assets(AssetKind.KTX2):
        pixels, width, height = texture.decode_ktx(asset.data)
        assert len(pixels) == width * height * 4, asset
        assert texture.decode_texture_slot(asset.data) == (pixels, width, height), asset
