"""Thin wrappers over the lazily imported asset conversion tools.

Every call runs inside the dynamic boundary, so a converter failure or a lazy
import that cannot resolve surfaces as one catchable error type.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal
lazy import xml.etree.ElementTree as ET  # ruff: ignore[suspicious-xml-etree-import] - Writer only

lazy from defusedxml.ElementTree import fromstring as defused_fromstring

from fleasion.utils.animation.rig import Rig
lazy from fleasion.cache.tools import orm_compositor, rgba_ktx2
lazy from fleasion.cache.tools.image_to_ktx2 import converter as image_to_ktx2
lazy from fleasion.cache.tools.solidmodel_converter import (
    converter as solidmodel_converter,
    csg_mesh,
    mesh_intermediary,
    obj_to_csg,
)
lazy from fleasion.cache.tools.solidmodel_converter.rbxm import serializer
lazy from fleasion.cache.tools.solidmodel_converter.rbxm.types import PropertyFormat, RbxProperty
lazy from fleasion.utils.animation import converter as anim_converter, r15_to_r6, rig_data
lazy from fleasion.utils.formats.zstd import zstd_decompress_frame

from .boundary import dynamic_boundary

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.cache.tools.solidmodel_converter.rbxm.types import RbxDocument
    from fleasion.utils.animation.r15_to_r6 import JointMap, PartMap

type MipmapMode = Literal['color', 'normal', 'linear']

_MAX_ZSTD_SIZE = 64 * 1024 * 1024


#
# Compression
#


def zstd_decompress(data: bytes) -> bytes:
    with dynamic_boundary:
        return zstd_decompress_frame(data, max_size=_MAX_ZSTD_SIZE)


#
# Meshes and SolidModels
#


def deserialize_rbxm(data: bytes) -> RbxDocument:
    with dynamic_boundary:
        return solidmodel_converter.deserialize_rbxm(data)


def detect_csgmdl_version(data: bytes) -> int | None:
    with dynamic_boundary:
        return csg_mesh.detect_csgmdl_version(data)


def export_csg_mesh(obj_path: Path, *, version: int) -> bytes:
    with dynamic_boundary:
        return obj_to_csg.export_csg_mesh(obj_path, version=version)


def write_rbxm(doc: RbxDocument) -> bytes:
    with dynamic_boundary:
        return serializer.write_rbxm(doc)


def make_rbx_property(name: str, fmt_name: str, value: object) -> RbxProperty:
    with dynamic_boundary:
        return RbxProperty(name=name, fmt=PropertyFormat[fmt_name], value=value)


def mesh_file_to_cached_obj(path: Path) -> Path:
    with dynamic_boundary:
        return mesh_intermediary.mesh_file_to_cached_obj(path)


def bin_file_to_cached_obj(path: Path) -> Path:
    with dynamic_boundary:
        return mesh_intermediary.bin_file_to_cached_obj(path)


def rbxmx_file_to_cached_obj(path: Path) -> Path:
    with dynamic_boundary:
        return mesh_intermediary.rbxmx_file_to_cached_obj(path)


def is_binary_rbxm(data: bytes) -> bool:
    with dynamic_boundary:
        return mesh_intermediary.is_binary_rbxm(data)


#
# Animations
#


def detect_rig(data: bytes) -> Rig:
    with dynamic_boundary:
        return anim_converter.detect_rig(data)


def rbxm_to_rbxmx(data: bytes) -> bytes:
    with dynamic_boundary:
        return anim_converter.rbxm_to_rbxmx(data)


def curve_anim_to_keyframe_xml(data: bytes) -> bytes:
    with dynamic_boundary:
        return r15_to_r6.curve_anim_to_keyframe_xml(data)


def keyframe_to_curve_anim(data: bytes) -> bytes:
    with dynamic_boundary:
        return r15_to_r6.keyframe_to_curve_anim(data)


def sanitize_xml(data: bytes) -> str:
    with dynamic_boundary:
        return r15_to_r6.sanitize_xml(data)


def parse_xml(data: bytes | str) -> ET.Element:
    with dynamic_boundary:
        return defused_fromstring(data)


def element_tree(root: ET.Element) -> ET.ElementTree[ET.Element]:
    with dynamic_boundary:
        return ET.ElementTree(root)


def rig_maps() -> tuple[PartMap, JointMap, PartMap, JointMap]:
    with dynamic_boundary:
        return rig_data.R6_PARTS, rig_data.R6_JOINTS, rig_data.R15_PARTS, rig_data.R15_JOINTS


def convert_keyframe(keyframe: ET.Element, target_rig: Rig) -> None:
    """Retarget one Keyframe between the R6 and R15 rigs in place."""
    with dynamic_boundary:
        r6_parts, r6_joints, r15_parts, r15_joints = rig_maps()
        convert = (
            r15_to_r6.convert_keyframe_r15_to_r6
            if target_rig is Rig.R6
            else r15_to_r6.convert_keyframe_r6_to_r15
        )
        convert(keyframe, r6_parts, r6_joints, r15_parts, r15_joints)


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
