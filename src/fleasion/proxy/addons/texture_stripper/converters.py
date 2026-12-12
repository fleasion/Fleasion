"""Thin wrappers over the lazily imported asset conversion tools.

Every call runs inside the dynamic boundary, so a converter failure or a lazy
import that cannot resolve surfaces as one catchable error type.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

lazy from fleasion.cache.tools import orm_compositor, rgba_ktx2
lazy from fleasion.cache.tools.image_to_ktx2 import converter as image_to_ktx2
lazy from fleasion.utils.formats.zstd import zstd_decompress_frame

from .boundary import dynamic_boundary

if TYPE_CHECKING:
    from pathlib import Path

type MipmapMode = Literal['color', 'normal', 'linear']

_MAX_ZSTD_SIZE = 64 * 1024 * 1024


#
# Compression
#


def zstd_decompress(data: bytes) -> bytes:
    with dynamic_boundary:
        return zstd_decompress_frame(data, max_size=_MAX_ZSTD_SIZE)


#
# Textures
#


def image_to_ktx2_path(path: Path, *, mipmap_mode: MipmapMode = 'color') -> Path:
    with dynamic_boundary:
        return image_to_ktx2.get_or_create_ktx2_from_image(path, mipmap_mode=mipmap_mode)


def rgba8_ktx2_cache_version() -> bytes:
    with dynamic_boundary:
        return rgba_ktx2.RGBA8_KTX2_CACHE_VERSION


def read_rgba8_ktx2_levels(data: bytes) -> tuple[list[bytes], int, int] | None:
    with dynamic_boundary:
        return rgba_ktx2.read_rgba8_ktx2_levels(data)


def write_rgba8_ktx2(
    rgba: bytes, width: int, height: int, out_path: Path, *, mipmap_mode: MipmapMode
) -> None:
    with dynamic_boundary:
        rgba_ktx2.write_rgba8_ktx2(rgba, width, height, out_path, mipmap_mode=mipmap_mode)


def composite_orm(
    baseline: Path | None,
    channels: dict[str, Path | None],
    *,
    cache_dir: Path,
    normal_source: Path | None,
    normal_baseline: Path | None,
) -> str | None:
    with dynamic_boundary:
        return orm_compositor.composite_orm(
            baseline,
            channels,
            cache_dir,
            normal_source=normal_source,
            normal_baseline=normal_baseline,
        )
