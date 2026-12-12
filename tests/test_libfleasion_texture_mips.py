import io
import struct
from pathlib import Path

from PIL import Image

from libfleasion import texture
from libfleasion.texture import MipChain, MipmapMode, RgbaImage


def _base_level(data: bytes) -> tuple[bytes, int, int] | None:
    """The base level, width and height of an RGBA8 KTX2 file."""
    parsed = MipChain.read(data)
    if parsed is None:
        return None
    levels, width, height = parsed.levels, parsed.width, parsed.height
    return levels[0], width, height


def test_rgba8_ktx2_round_trips_to_png(tmp_path: Path) -> None:
    rgba = bytes(
        (
            255,
            0,
            0,
            255,
            0,
            255,
            0,
            255,
            0,
            0,
            255,
            255,
            255,
            255,
            255,
            128,
        )
    )
    ktx_path = tmp_path / 'sample.ktx2'

    ktx_path.write_bytes(RgbaImage(2, 2, rgba).to_ktx2())
    data = ktx_path.read_bytes()

    assert data[:12] == texture.KTX2_MAGIC
    assert struct.unpack_from('<I', data, 12)[0] == texture.VK_FORMAT_R8G8B8A8_UNORM
    assert struct.unpack_from('<I', data, 40)[0] == 2
    kvd_offset, kvd_length = struct.unpack_from('<II', data, 56)
    assert kvd_length == 60
    assert data[kvd_offset + 4 : kvd_offset + 13] == b'KTXwriter'
    assert _base_level(data) == (rgba, 2, 2)

    png = texture.ktx_to_png(data)
    image = Image.open(io.BytesIO(png))
    assert image.mode == 'RGBA'
    assert image.size == (2, 2)
    assert image.tobytes() == rgba


def test_rgba8_ktx2_writes_full_level_index_smallest_level_first(tmp_path: Path) -> None:
    rgba = bytes(range(64))
    ktx_path = tmp_path / 'mipped.ktx2'

    ktx_path.write_bytes(RgbaImage(4, 4, rgba).to_ktx2(mipmap_mode=MipmapMode.LINEAR))
    data = ktx_path.read_bytes()

    assert struct.unpack_from('<I', data, 40)[0] == 3
    entries = [struct.unpack_from('<QQQ', data, 80 + 24 * i) for i in range(3)]
    assert [entry[1] for entry in entries] == [64, 16, 4]
    assert [entry[2] for entry in entries] == [64, 16, 4]
    assert entries[2][0] < entries[1][0] < entries[0][0]

    parsed = MipChain.read(data)
    assert parsed is not None
    levels, width, height = parsed.levels, parsed.width, parsed.height
    assert (width, height) == (4, 4)
    assert [len(level) for level in levels] == [64, 16, 4]
    assert levels[0] == rgba


def test_linear_mip_generation_uses_box_average_with_nearest_even_rounding() -> None:
    rgba = bytes(
        (
            0,
            0,
            0,
            0,
            1,
            0,
            255,
            255,
            2,
            1,
            0,
            0,
            3,
            1,
            255,
            255,
        )
    )

    levels = RgbaImage(2, 2, rgba).mip_chain(mipmap_mode=MipmapMode.LINEAR).levels

    assert levels == [rgba, bytes((2, 0, 128, 128))]


def test_color_mip_generation_filters_rgb_in_gamma2_space() -> None:
    rgba = bytes(
        (
            0,
            0,
            0,
            0,
            255,
            255,
            255,
            255,
            0,
            0,
            0,
            0,
            255,
            255,
            255,
            255,
        )
    )

    levels = RgbaImage(2, 2, rgba).mip_chain(mipmap_mode=MipmapMode.COLOR).levels

    assert levels == [rgba, bytes((180, 180, 180, 128))]


def test_normal_mip_generation_bilinearly_filters_and_renormalizes_vectors() -> None:
    rgba = bytes(
        (
            255,
            128,
            128,
            0,
            128,
            255,
            128,
            255,
            255,
            128,
            128,
            0,
            128,
            255,
            128,
            255,
        )
    )

    normal_levels = RgbaImage(2, 2, rgba).mip_chain(mipmap_mode=MipmapMode.NORMAL).levels
    linear_levels = RgbaImage(2, 2, rgba).mip_chain(mipmap_mode=MipmapMode.LINEAR).levels

    assert normal_levels == [rgba, bytes((218, 218, 128, 128))]
    assert linear_levels == [rgba, bytes((192, 192, 128, 128))]


def test_normal_mips_are_resampled_directly_from_base_level() -> None:
    rgba = bytes(
        (
            255,
            128,
            128,
            255,
            128,
            255,
            128,
            255,
            128,
            128,
            255,
            255,
            0,
            128,
            128,
            255,
            128,
            0,
            128,
            255,
            128,
            128,
            0,
            255,
            220,
            180,
            180,
            255,
            60,
            190,
            180,
            255,
            200,
            100,
            180,
            255,
            100,
            220,
            160,
            255,
            160,
            80,
            230,
            255,
            180,
            180,
            180,
            255,
            80,
            80,
            230,
            255,
            230,
            80,
            160,
            255,
            80,
            230,
            160,
            255,
            128,
            128,
            255,
            255,
        )
    )

    levels = RgbaImage(4, 4, rgba).mip_chain(mipmap_mode=MipmapMode.NORMAL).levels

    assert levels[-1] == bytes((168, 174, 239, 255))


def test_explicit_rgba8_mips_round_trip_without_regeneration(tmp_path: Path) -> None:
    base = bytes(range(16))
    authored_tail = bytes((9, 8, 7, 6))
    ktx_path = tmp_path / 'authored.ktx2'

    ktx_path.write_bytes(MipChain(2, 2, [base, authored_tail]).to_ktx2())

    assert MipChain.read(ktx_path.read_bytes()) == MipChain(2, 2, [base, authored_tail])


def test_rgba8_ktx2_convert_handles_prefixed_magic(tmp_path: Path) -> None:
    rgba = bytes(
        (
            12,
            34,
            56,
            255,
            78,
            90,
            123,
            64,
        )
    )
    ktx_path = tmp_path / 'sample.ktx2'

    ktx_path.write_bytes(RgbaImage(1, 2, rgba).to_ktx2())
    data = b'WRAP' + ktx_path.read_bytes()

    png = texture.ktx_to_png(data)
    image = Image.open(io.BytesIO(png))
    assert image.mode == 'RGBA'
    assert image.size == (1, 2)
    assert image.tobytes() == rgba


def test_ktx1_header_uses_width_and_height_offsets() -> None:
    ktx1_magic = b'\xabKTX 11\xbb\r\n\x1a\n'
    header = ktx1_magic + struct.pack(
        '<13I',
        0x04030201,  # endianness
        0,  # glType
        1,  # glTypeSize
        0,  # glFormat
        0x8D64,  # glInternalFormat: ETC1 RGB8
        6407,  # glBaseInternalFormat: GL_RGB, not image width
        4,
        4,
        0,
        0,
        1,
        1,
        0,
    )
    data = header + struct.pack('<I', 8) + (b'\0' * 8)

    png = texture.ktx_to_png(data)

    image = Image.open(io.BytesIO(png))
    assert image.size == (4, 4)


def test_ktx1_convert_handles_prefixed_magic() -> None:
    ktx1_magic = b'\xabKTX 11\xbb\r\n\x1a\n'
    header = ktx1_magic + struct.pack(
        '<13I',
        0x04030201,
        0,
        1,
        0,
        0x8D64,
        6407,
        4,
        4,
        0,
        0,
        1,
        1,
        0,
    )
    data = b'KTXP' + header + struct.pack('<I', 8) + (b'\0' * 8)

    png = texture.ktx_to_png(data)

    image = Image.open(io.BytesIO(png))
    assert image.size == (4, 4)

