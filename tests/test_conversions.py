from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from PIL import Image

from fleasion.cache import conversions
from libfleasion import texture
from libfleasion.texture import MipChain, MipmapMode, TextureMap

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(conversions, 'APP_CACHE_DIR', tmp_path / 'cache')
    monkeypatch.setattr(conversions, 'ORM_COMPOSITES_DIR', tmp_path / 'orm')


def _checker(path: Path) -> bytes:
    image = Image.new('RGBA', (4, 4))
    image.putdata(
        [
            (255, 255, 255, 255) if (x + y) % 2 else (0, 0, 0, 255)
            for y in range(4)
            for x in range(4)
        ]
    )
    image.save(path)
    return image.tobytes()


def test_images_get_full_mips_cached_by_mode(tmp_path: Path) -> None:
    image_path = tmp_path / 'checker.png'
    pixels = _checker(image_path)

    color_path = conversions.texture_ktx2(image_path, MipmapMode.COLOR)
    linear_path = conversions.texture_ktx2(image_path, MipmapMode.LINEAR)

    assert color_path != linear_path
    assert conversions.texture_ktx2(image_path, MipmapMode.COLOR) == color_path

    color = MipChain.read(color_path)
    linear = MipChain.read(linear_path)
    assert color is not None
    assert linear is not None

    color_levels, width, height = color.levels, color.width, color.height
    linear_levels, linear_width, linear_height = linear.levels, linear.width, linear.height
    assert (width, height) == (4, 4)
    assert (linear_width, linear_height) == (4, 4)
    assert len(color_levels) == len(linear_levels) == 3
    assert color_levels[0] == linear_levels[0] == pixels
    assert color_levels[1] != linear_levels[1]


def test_an_edited_image_converts_again(tmp_path: Path) -> None:
    image_path = tmp_path / 'checker.png'
    _checker(image_path)
    first = conversions.texture_ktx2(image_path, MipmapMode.COLOR)

    Image.new('RGBA', (2, 2), (9, 9, 9, 255)).save(image_path)
    second = conversions.texture_ktx2(image_path, MipmapMode.COLOR)

    assert second != first
    assert MipChain.read(second) is not None


def test_ktx2_keeps_an_authored_mip_chain(tmp_path: Path) -> None:
    source = tmp_path / 'authored.ktx2'
    base = bytes(range(16))
    tail = bytes((9, 8, 7, 6))
    source.write_bytes(MipChain(2, 2, [base, tail]).to_ktx2())

    assert conversions.texture_ktx2(source, MipmapMode.COLOR) == source


def test_single_level_ktx2_gets_its_missing_mips(tmp_path: Path) -> None:
    source = tmp_path / 'single-level.ktx2'
    base = bytes(range(16))
    source.write_bytes(MipChain(2, 2, [base]).to_ktx2())

    parsed = MipChain.read(conversions.texture_ktx2(source, MipmapMode.LINEAR))

    assert parsed is not None
    levels, width, height = parsed.levels, parsed.width, parsed.height
    assert (width, height) == (2, 2)
    assert levels[0] == base
    assert len(levels) == 2


def test_undecodable_images_raise(tmp_path: Path) -> None:
    source = tmp_path / 'broken.png'
    source.write_bytes(b'not an image')

    with pytest.raises(texture.TextureError):
        conversions.texture_ktx2(source, MipmapMode.COLOR)


def test_orm_composites_are_cached_by_their_inputs(tmp_path: Path) -> None:
    roughness = tmp_path / 'roughness.png'
    Image.new('L', (2, 2), 40).save(roughness)

    composite = conversions.orm_composite({TextureMap.ROUGHNESS: roughness})
    cleared = conversions.orm_composite({TextureMap.ROUGHNESS: None})

    assert composite.parent == tmp_path / 'orm'
    assert composite != cleared
    assert conversions.orm_composite({TextureMap.ROUGHNESS: roughness}) == composite

    parsed = MipChain.read(composite)
    assert parsed is not None
    levels, width, height = parsed.levels, parsed.width, parsed.height
    assert (width, height) == (texture.DEFAULT_ORM_SIZE, texture.DEFAULT_ORM_SIZE)
    assert levels[0][:4] == bytes((0, 40, 0, 128))
