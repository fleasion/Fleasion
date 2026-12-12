"""Thin wrappers over the lazily imported asset conversion tools.

Every call runs inside the dynamic boundary, so a converter failure or a lazy
import that cannot resolve surfaces as one catchable error type.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from libfleasion.texture import MipmapMode

lazy from fleasion.cache.tools import orm_compositor
lazy from fleasion.cache.tools.image_to_ktx2 import converter as image_to_ktx2

from .boundary import dynamic_boundary

if TYPE_CHECKING:
    from pathlib import Path


#
# Textures
#


def image_to_ktx2_path(path: Path, *, mipmap_mode: MipmapMode = MipmapMode.COLOR) -> Path:
    with dynamic_boundary:
        return image_to_ktx2.get_or_create_ktx2_from_image(path, mipmap_mode=mipmap_mode)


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
