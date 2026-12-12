"""Mesh replacements: OBJ intermediaries and SolidModel CSG injection."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.utils import format_count, log_buffer
lazy from fleasion.cache.tools.solidmodel_converter import mesh_intermediary
lazy from libfleasion import csg, rbx

from .boundary import BEST_EFFORT_ERRORS, dynamic_boundary

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.cache.tools.solidmodel_converter.mesh_intermediary import MeshFormat


def inject_obj_into_solidmodel(
    bin_data: bytes, obj_path: Path, *, prefer_v3: bool = False
) -> bytes:
    """Match the source mesh version unless a direct OBJ replacement requires v3."""
    # Keep decoding, replacement and serialization inside the same fallback boundary
    with dynamic_boundary:
        doc = rbx.Document.read(bin_data)
        count, version = csg.replace_mesh(doc, obj_path, version=3 if prefer_v3 else None)
        result = doc.to_rbxm()
    log_buffer.log('SolidModel', f'Injected CSGMDL v{version} into {format_count(count, "root")}')
    return result


def is_csgmdl_bin(path: Path) -> bool:
    """Check whether a binary replacement has an injectable CSG surface."""
    try:
        with dynamic_boundary:
            return rbx.classify(path) == rbx.DocumentKind.RBXM and csg.has_mesh(
                rbx.Document.read(path)
            )
    except BEST_EFFORT_ERRORS:
        return False


def to_obj(path: Path, kind: MeshFormat, context: str) -> Path | None:
    """Log a failed conversion and let the router fall back to the original asset."""
    try:
        with dynamic_boundary:
            return mesh_intermediary.cached_obj(path, kind)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{context}: .{kind}->OBJ failed: {exc}')
        return None
