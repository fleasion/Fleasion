from pathlib import Path

import numpy as np
from PIL import Image

from libfleasion import texture


def _rgba_level(data: bytes, width: int, height: int) -> np.ndarray:
    return np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)


def test_orm_mips_filter_linear_channels_and_roughness_in_squared_space() -> None:
    orm = np.array(
        [
            [[0, 0, 0, 0], [1, 255, 255, 0]],
            [[2, 0, 0, 255], [3, 255, 255, 255]],
        ],
        dtype=np.uint8,
    )
    flat_normal = np.full((2, 2, 4), 255, dtype=np.uint8)
    flat_normal[:, :, 0] = 128
    flat_normal[:, :, 1] = 128

    levels = texture.RgbaImage(2, 2, orm.tobytes()).orm_mip_chain(normal=texture.RgbaImage(2, 2, flat_normal.tobytes())).levels
    child = _rgba_level(levels[1], 1, 1)[0, 0]

    # R/B/A remain ordinary linear BOX averages. Roughness is the RMS of the
    # base roughness values when the normal map contributes no meaningful variance.
    assert tuple(child) == (2, 180, 128, 128)


def test_orm_roughness_mips_increase_with_normal_variance() -> None:
    orm = np.zeros((2, 2, 4), dtype=np.uint8)
    divergent_normal = np.array(
        [
            [[255, 128, 128, 255], [0, 128, 128, 255]],
            [[255, 128, 128, 255], [0, 128, 128, 255]],
        ],
        dtype=np.uint8,
    )

    without_normals = _rgba_level(texture.RgbaImage(2, 2, orm.tobytes()).orm_mip_chain().levels[1], 1, 1)[0, 0]
    with_normals = _rgba_level(
        texture.RgbaImage(2, 2, orm.tobytes()).orm_mip_chain(normal=texture.RgbaImage(2, 2, divergent_normal.tobytes())).levels[1], 1, 1
    )[0, 0]

    assert without_normals[1] == 0
    assert with_normals[1] == 255


def test_composite_orm_uses_normal_source_for_roughness_mips(tmp_path: Path) -> None:
    baseline = tmp_path / 'orm.ktx2'
    base_orm = np.zeros((2, 2, 4), dtype=np.uint8)
    base_orm[:, :, 1] = 64
    base_orm[:, :, 3] = 128
    baseline.write_bytes(texture.MipChain(2, 2, [base_orm.tobytes()]).to_ktx2())

    roughness = tmp_path / 'roughness.png'
    Image.fromarray(np.zeros((2, 2), dtype=np.uint8), 'L').save(roughness)

    normal = tmp_path / 'normal.png'
    normal_rgba = np.array(
        [
            [[255, 128, 128, 255], [0, 128, 128, 255]],
            [[255, 128, 128, 255], [0, 128, 128, 255]],
        ],
        dtype=np.uint8,
    )
    Image.fromarray(normal_rgba, 'RGBA').save(normal)

    output = texture.composite_orm(
        {texture.TextureMap.ROUGHNESS: roughness}, baseline=baseline, normal=normal
    )

    parsed = texture.MipChain.read(output)
    assert parsed is not None
    levels, width, height = parsed.levels, parsed.width, parsed.height
    assert (width, height) == (2, 2)
    assert len(levels) == 2
    child = _rgba_level(levels[1], 1, 1)[0, 0]
    assert child[1] == 255


def test_orm_roughness_variance_understands_roblox_dxt5nm_normals() -> None:
    orm = np.zeros((2, 2, 4), dtype=np.uint8)
    dxt5nm = np.zeros((2, 2, 4), dtype=np.uint8)
    dxt5nm[:, :, 0] = 255
    dxt5nm[:, :, 1] = 128
    dxt5nm[:, :, 2] = 0
    dxt5nm[:, 0, 3] = 255
    dxt5nm[:, 1, 3] = 0

    child = _rgba_level(texture.RgbaImage(2, 2, orm.tobytes()).orm_mip_chain(normal=texture.RgbaImage(2, 2, dxt5nm.tobytes())).levels[1], 1, 1)[
        0, 0
    ]

    # Alpha carries X in Roblox's native-Windows DXT5nm encoding. If it were
    # ignored as ordinary RGBA alpha, every RGB texel above would be identical
    # and the roughness variance adjustment would remain zero.
    assert child[1] > 0
