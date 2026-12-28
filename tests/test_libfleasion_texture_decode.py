from __future__ import annotations

import io
import struct
from compression.zstd import compress as zstd_compress

from PIL import Image

import pytest
from libfleasion import texture

# What Fleasion's former Python ETC decoder produced for the blocks below
ETC2_RGB_PIXELS = bytes.fromhex(
    '000010ff000010ff051526ff051526ff112132ff112132ff112132ff112132ff'
    '000000ff000000ff000000ff000000ff122a43ff122a43ff122a43ff122a43ff'
)
ETC2_RGBA_PIXELS = bytes.fromhex(
    '3c4c5d003c4c5d00a4b4c500a4b4c500dcecfd00dcecfd06dcecfd06dcecfd00'
    '223b5302223b5300223b5300223b5309223b5300223b5302223b5309223b530c'
)
ETC2_RGB_YCOCG_PIXELS = bytes.fromhex(
    '0000f0ff0000f0ff0000eaff0000eaff0000deff0000deff0000deff0000deff'
    '0000ffff0000ffff0000ffff0000ffff0000d5ff0000d5ff0000d5ff0000d5ff'
)


def _make_etc2_ktx2(
    vk_format: int,
    raw_blocks: bytes,
    *,
    zstd: bool,
    color_space: str | None = None,
) -> bytes:
    payload = zstd_compress(raw_blocks) if zstd else raw_blocks
    supercompression = 2 if zstd else 0
    kvd = b''
    if color_space is not None:
        entry = b'colorSpace\x00' + color_space.encode('utf-8') + b'\x00'
        kvd = struct.pack('<I', len(entry)) + entry
        kvd += b'\x00' * ((-len(kvd)) % 4)
    kvd_offset = 80 + 24 if kvd else 0
    level_offset = 80 + 24 + len(kvd)
    return b''.join(
        (
            texture.KTX2_MAGIC,
            struct.pack(
                '<9I',
                vk_format,
                1,
                4,
                4,
                0,
                0,
                1,
                1,
                supercompression,
            ),
            struct.pack('<IIIIQQ', 0, 0, kvd_offset, len(kvd), 0, 0),
            struct.pack('<QQQ', level_offset, len(payload), len(raw_blocks)),
            kvd,
            payload,
        )
    )


def _png_rgba(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as image:
        return image.convert('RGBA').tobytes()


def test_convert_ktx2_etc2_rgb_without_supercompression() -> None:
    raw_blocks = bytes.fromhex('0011223344556677')
    data = _make_etc2_ktx2(147, raw_blocks, zstd=False)

    png = texture.ktx_to_png(data)

    assert _png_rgba(png) == ETC2_RGB_PIXELS


def test_convert_ktx2_etc2_rgba_with_zstd_supercompression() -> None:
    raw_blocks = bytes.fromhex('00112233445566778899aabbccddeeff')
    data = _make_etc2_ktx2(151, raw_blocks, zstd=True)

    png = texture.ktx_to_png(data)

    assert _png_rgba(png) == ETC2_RGBA_PIXELS


def test_convert_ktx2_etc2_undoes_roblox_gamma2_ycocg_layout() -> None:
    raw_blocks = bytes.fromhex('0011223344556677')
    data = _make_etc2_ktx2(
        147,
        raw_blocks,
        zstd=True,
        color_space='Gamma2YCoCg',
    )

    png = texture.ktx_to_png(data)

    assert _png_rgba(png) == ETC2_RGB_YCOCG_PIXELS


def test_convert_ktx2_etc2_rejects_wrong_uncompressed_length() -> None:
    data = bytearray(_make_etc2_ktx2(147, bytes(8), zstd=True))
    struct.pack_into('<Q', data, 80 + 16, 16)

    with pytest.raises(texture.TextureError):
        texture.ktx_to_png(bytes(data))


@pytest.mark.parametrize('zstd', [False, True])
def test_convert_ktx2_reads_bc1(*, zstd: bool) -> None:
    # Pure red in 5:6:5, for every pixel
    data = _make_etc2_ktx2(131, bytes.fromhex('00f800f800000000'), zstd=zstd)

    assert _png_rgba(texture.ktx_to_png(data)) == b'\xff\x00\x00\xff' * 16
