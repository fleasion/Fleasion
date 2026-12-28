"""Check that libfleasion's enums are real ``enum.Enum`` classes, converted to and from Rust."""

from __future__ import annotations

import copy
import enum
import pickle

import pytest
from libfleasion import animation, asset, keyscan, rbx, texture

ENUMS = [
    animation.Rig,
    asset.AssetKind,
    keyscan.Client,
    rbx.Format,
    texture.MipmapMode,
    texture.TextureMap,
]


@pytest.mark.parametrize('cls', ENUMS, ids=lambda cls: cls.__name__)
def test_enums_are_python_enums(cls: type[enum.Enum]) -> None:
    assert issubclass(cls, enum.Enum)
    assert cls.__module__ == f'libfleasion.{cls.__module__.rsplit(".", 1)[1]}'
    assert cls.__doc__
    for member in cls:
        assert cls[member.name] is member
        assert cls(member.value) is member
        assert str(member) == f'{member}' == member.value
        assert pickle.loads(pickle.dumps(member)) is member
        assert copy.deepcopy(member) is member


def test_variant_names_become_screaming_snake_case() -> None:
    assert {'TEXTURE_PACK', 'KTX2', 'MP3'} <= {kind.name for kind in asset.AssetKind}
    assert [rig.name for rig in animation.Rig] == ['R6', 'R15', 'UNKNOWN']


def test_rust_returns_the_members_themselves() -> None:
    assert animation.detect_rig(b'not an animation') is animation.Rig.UNKNOWN
    assert asset.classify(b'\x89PNG\r\n\x1a\n' + bytes(24)) is asset.AssetKind.PNG
    assert texture.mipmap_mode_for_texture_name('wall_normal.png') is texture.MipmapMode.NORMAL
    pack = texture.TexturePack.read(b'<roblox><color>12</color></roblox>')
    assert pack.entries[0].map is texture.TextureMap.COLOR
    assert pack.asset_id(texture.TextureMap.COLOR) == 12


@pytest.mark.parametrize('value', ['R6', 0, texture.MipmapMode.COLOR, None])
def test_only_members_convert_to_rust(value: object) -> None:
    with pytest.raises(TypeError, match=r'expected libfleasion\.animation\.Rig'):
        animation.convert_rig(b'', value)  # pyright: ignore[reportArgumentType]


def test_members_have_properties_computed_in_rust() -> None:
    assert asset.AssetKind.TEXTURE_PACK.extension == '.xml'
    assert asset.AssetKind.KTX2.is_image and asset.AssetKind.KTX2.is_texture
    assert not asset.AssetKind.PNG.is_texture
    assert [texture_map.index for texture_map in texture.TextureMap] == list(range(6))
    assert texture.TextureMap.HEIGHT.orm_channel == 3
    assert texture.TextureMap.COLOR.orm_channel is None
    assert texture.TextureMap.from_index(2) is texture.TextureMap.METALNESS
    assert texture.TextureMap.from_index(9) is None
    assert rbx.Format['Vector3'] is rbx.Format.Vector3
