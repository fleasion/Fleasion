"""Check libfleasion.texture's bindings, which replaced Fleasion's Python texture tools.

How each function matches the Python tools bit for bit was checked against
them before they moved to legacy/; the tests for each tool's behaviour are in
test_libfleasion_texture_decode.py, test_libfleasion_texture_mips.py and
test_orm_compositor.py.
"""

from __future__ import annotations

import io
import pickle
from pathlib import Path

import pytest
from libfleasion import texture
from libfleasion.texture import MipChain, MipmapMode, RgbaImage
from PIL import Image

from tests.asset_corpus import AssetKind, corpus_assets


def test_errors_are_value_errors() -> None:
    assert issubclass(texture.TextureError, ValueError)
    assert texture.TextureError.__module__ == 'libfleasion.texture'
    with pytest.raises(texture.TextureError, match='not a KTX'):
        texture.ktx_to_png(b'plain bytes')
    assert MipChain.read(b'plain bytes') is None


def test_magic_constants() -> None:
    assert texture.KTX1_MAGIC == b'\xabKTX 11\xbb\r\n\x1a\n'
    assert texture.KTX2_MAGIC == b'\xabKTX 20\xbb\r\n\x1a\n'


def test_rgba8_files_round_trip() -> None:
    image = RgbaImage(4, 3, bytes(range(48)))
    chain = image.mip_chain(mipmap_mode=MipmapMode.NORMAL)
    assert (chain.width, chain.height, len(chain.levels)) == (4, 3, 3)
    assert chain.base() == image
    data = chain.to_ktx2()
    assert data == image.to_ktx2(mipmap_mode=MipmapMode.NORMAL)
    assert MipChain.read(data) == chain
    assert MipChain(4, 3, chain.levels) == chain
    assert texture.decode_image(b'WRAP' + data) == image


def test_values_repr_and_pickle() -> None:
    image = RgbaImage(2, 1, bytes(range(8)))
    chain = image.mip_chain()
    assert repr(image) == '<RgbaImage 2x1>'
    assert repr(chain) == '<MipChain 2x1, 2 levels>'
    assert pickle.loads(pickle.dumps(image)) == image
    assert pickle.loads(pickle.dumps(chain)) == chain


def test_png_encoding() -> None:
    rgba = bytes(range(24))
    png = RgbaImage(3, 2, rgba).to_png()
    with Image.open(io.BytesIO(png)) as image:
        assert image.mode == 'RGBA'
        assert image.size == (3, 2)
        assert image.tobytes() == rgba


def test_arguments_are_checked() -> None:
    image = RgbaImage(2, 2, bytes(16))
    with pytest.raises(TypeError):
        image.mip_chain(mipmap_mode='color')  # pyright: ignore[reportArgumentType]
    with pytest.raises(texture.TextureError, match='size mismatch'):
        RgbaImage(1, 1, bytes(5))
    with pytest.raises(texture.TextureError, match='invalid image dimensions'):
        RgbaImage(0, 1, b'')
    with pytest.raises(texture.TextureError, match='size mismatch'):
        MipChain(1, 1, [bytes(3)])
    with pytest.raises(texture.TextureError, match='empty'):
        image.resize(0, 1)
    with pytest.raises(texture.TextureError, match='non-negative'):
        image.orm_mip_chain(roughness_variance_scale=-1.0)
    with pytest.raises(texture.TextureError, match='must match'):
        image.orm_mip_chain(normal=RgbaImage(1, 1, bytes(4)))


def test_corpus_textures_decode() -> None:
    for asset in corpus_assets(AssetKind.KTX2):
        image = texture.decode_image(asset.data)
        assert len(image.pixels) == image.width * image.height * 4, asset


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
        expected = RgbaImage(rgba.width, rgba.height, rgba.tobytes())
    assert texture.decode_image(data) == expected
    assert texture.image_to_ktx2(data) == expected.to_ktx2()


def test_images_decode_ktx_and_refuse_the_rest(tmp_path: Path) -> None:
    rgba = bytes(range(16))
    ktx2 = MipChain(2, 2, [rgba]).to_ktx2()
    assert texture.decode_image(b'WRAP' + ktx2) == RgbaImage(2, 2, rgba)

    # TGA has no magic, so only its extension names it
    tga = tmp_path / 'image.tga'
    Image.frombytes('RGBA', (2, 2), rgba).save(tga)
    assert texture.decode_image(tga) == RgbaImage(2, 2, rgba)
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
    parsed = MipChain.read(out)
    assert parsed is not None
    assert (parsed.width, parsed.height) == (texture.DEFAULT_ORM_SIZE, texture.DEFAULT_ORM_SIZE)
    assert parsed.levels[0][:4] == bytes((0, 255, 0, 128))


def test_images_become_png_and_png_stays_as_it_is(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    Image.new('RGB', (3, 2), (10, 20, 30)).save(buffer, format='PNG')
    png = buffer.getvalue()
    assert texture.image_to_png(png) == png

    buffer = io.BytesIO()
    Image.new('RGB', (3, 2), (200, 0, 0)).save(buffer, format='JPEG')
    converted = texture.image_to_png(buffer.getvalue())
    with Image.open(io.BytesIO(converted)) as image:
        assert (image.format, image.size) == ('PNG', (3, 2))

    out = tmp_path / 'image.png'
    assert texture.image_to_png(png, out=out) is None
    assert out.read_bytes() == png

