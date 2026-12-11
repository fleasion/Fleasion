"""Uncompressed RGBA8 KTX2 textures with Roblox-style mips, built by libfleasion.

Roblox accepts uncompressed ``VK_FORMAT_R8G8B8A8_UNORM`` KTX2 files for local
TexturePack replacements. ``libfleasion.texture`` writes them, filtering mips
the way Roblox texture packs are: color maps in gamma-2 linear space, normal
maps as renormalized vectors resampled from the base, and packed linear maps
such as ORM and height channel by channel.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from libfleasion import texture

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

KTX2_MAGIC = texture.KTX2_MAGIC
"""The identifier that opens every KTX 2 file."""

VK_FORMAT_R8G8B8A8_UNORM = 37
"""The Vulkan format of the files written here."""

MipmapMode = Literal['color', 'linear', 'normal']

RGBA8_KTX2_CACHE_VERSION = b'rgba8-mips-v3-normal-base-renorm'
"""Keys cached conversions; changes whenever the bytes written would."""


def mipmap_mode_for_texture_name(name: str) -> MipmapMode:
    """Infer whether a texture path should use color, normal or linear mip filtering."""
    return texture.mipmap_mode_for_texture_name(name)


def generate_rgba8_mip_chain(
    rgba: bytes,
    width: int,
    height: int,
    *,
    mipmap_mode: MipmapMode = 'color',
) -> list[bytes]:
    """Generate a complete RGBA8 mip chain, including the supplied base level.

    Raises
    ------
    ValueError
        If the size or mode is invalid, or the pixels do not fit the size.
    """
    return texture.rgba8_mip_chain(bytes(rgba), width, height, mipmap_mode=mipmap_mode)


def write_rgba8_ktx2(
    rgba: bytes,
    width: int,
    height: int,
    out_path: Path,
    *,
    mipmap_mode: MipmapMode = 'color',
) -> None:
    """Write tightly packed RGBA8 bytes as a full-mip KTX2 file."""
    levels = generate_rgba8_mip_chain(rgba, width, height, mipmap_mode=mipmap_mode)
    write_rgba8_ktx2_levels(levels, width, height, out_path)


def write_rgba8_ktx2_levels(
    levels: Sequence[bytes],
    width: int,
    height: int,
    out_path: Path,
) -> None:
    """Write an explicitly supplied RGBA8 mip chain without resampling it."""
    data = texture.encode_rgba8_ktx2([bytes(level) for level in levels], width, height)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)


def read_rgba8_ktx2_levels(data: bytes) -> tuple[list[bytes], int, int] | None:
    """Return ``(levels, width, height)`` for uncompressed RGBA8 KTX2 data."""
    return texture.read_rgba8_ktx2_levels(bytes(data))


def read_rgba8_ktx2(data: bytes) -> tuple[bytes, int, int] | None:
    """Return base-level ``(rgba, width, height)`` for uncompressed RGBA8 KTX2 data."""
    parsed = read_rgba8_ktx2_levels(data)
    if parsed is None:
        return None
    levels, width, height = parsed
    return levels[0], width, height
