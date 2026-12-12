"""Check libfleasion.texture's bindings, which replaced Fleasion's Python texture tools.

How each function matches the Python tools bit for bit was checked against
them before they moved to legacy/; the tests for each tool's behaviour are in
test_libfleasion_texture_decode.py, test_libfleasion_texture_mips.py and
test_orm_compositor.py.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from libfleasion import texture
from libfleasion.texture import MipmapMode
from PIL import Image

from tests.asset_corpus import AssetKind, corpus_assets


def test_errors_are_value_errors() -> None:
    assert issubclass(texture.TextureError, ValueError)
    assert texture.TextureError.__module__ == 'libfleasion.texture'
    with pytest.raises(texture.TextureError, match='not a KTX'):
        texture.decode_ktx(b'plain bytes')
    assert texture.decode_texture_slot(b'plain bytes') is None


def test_magic_constants() -> None:
    assert texture.KTX1_MAGIC == b'\xabKTX 11\xbb\r\n\x1a\n'
    assert texture.KTX2_MAGIC == b'\xabKTX 20\xbb\r\n\x1a\n'


def test_rgba8_files_round_trip() -> None:
    rgba = bytes(range(48))
    levels = texture.rgba8_mip_chain(rgba, 4, 3, mipmap_mode=MipmapMode.NORMAL)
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
    with pytest.raises(TypeError):
        texture.rgba8_mip_chain(bytes(4), 1, 1, mipmap_mode='color')  # pyright: ignore[reportArgumentType]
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


@pytest.mark.parametrize(('format_', 'mode'), [('PNG', 'LA'), ('PNG', 'P'), ('GIF', 'P'), ('BMP', 'RGB'), ('WEBP', 'RGBA')])
def test_images_decode_as_pillow_converts_them(format_: str, mode: str) -> None:
    image = Image.new('RGBA', (5, 3))
    image.putdata([(x * 50, y * 80, 120, 255 - x * 40) for y in range(3) for x in range(5)])
    image = image.convert(mode)
    buffer = io.BytesIO()
    image.save(buffer, format=format_, lossless=True)
    data = buffer.getvalue()

    with Image.open(io.BytesIO(data)) as decoded:
        rgba = decoded.convert('RGBA')
        expected = (rgba.tobytes(), rgba.width, rgba.height)
    assert texture.decode_image(data) == expected
    assert texture.image_to_ktx2(data) == texture.rgba8_ktx2(*expected)


def test_images_decode_ktx_and_refuse_the_rest(tmp_path: Path) -> None:
    rgba = bytes(range(16))
    ktx2 = texture.encode_rgba8_ktx2([rgba], 2, 2)
    assert texture.decode_image(b'WRAP' + ktx2) == (rgba, 2, 2)

    # TGA has no magic, so only its extension names it
    tga = tmp_path / 'image.tga'
    Image.frombytes('RGBA', (2, 2), rgba).save(tga)
    assert texture.decode_image(tga) == (rgba, 2, 2)
    with pytest.raises(texture.TextureError):
        texture.decode_image(tga.read_bytes())

    with pytest.raises(texture.TextureError, match='not an image'):
        texture.decode_image(b'plain bytes')
    with pytest.raises(TypeError):
        texture.decode_image(str(tga))  # pyright: ignore[reportArgumentType]


def test_orm_composites_check_their_maps(tmp_path: Path) -> None:
    with pytest.raises(texture.TextureError, match='at least one'):
        texture.composite_orm({})
    with pytest.raises(texture.TextureError, match='texture of its own'):
        texture.composite_orm({texture.TextureMap.NORMAL: None})
    with pytest.raises(FileNotFoundError):
        texture.composite_orm({texture.TextureMap.HEIGHT: tmp_path / 'missing.png'})

    # An undecodable baseline gives way to the default texture
    out = tmp_path / 'orm.ktx2'
    assert texture.composite_orm({texture.TextureMap.HEIGHT: None}, baseline=b'junk', out=out) is None
    parsed = texture.read_rgba8_ktx2_levels(out)
    assert parsed is not None
    levels, width, height = parsed
    assert (width, height) == (texture.DEFAULT_ORM_SIZE, texture.DEFAULT_ORM_SIZE)
    assert levels[0][:4] == bytes((0, 255, 0, 128))
