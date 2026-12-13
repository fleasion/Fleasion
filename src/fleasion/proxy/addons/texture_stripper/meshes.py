"""Mesh replacements: OBJ intermediaries and SolidModel CSG injection."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.utils import format_count, log_buffer
lazy from fleasion.cache import conversions
lazy from libfleasion import asset, csg, rbx

from .boundary import BEST_EFFORT_ERRORS, dynamic_boundary

if TYPE_CHECKING:
    from pathlib import Path


def inject_obj_into_solidmodel(
    bin_data: bytes, obj_path: Path, *, prefer_v3: bool = False
) -> bytes:
    """Match the source mesh version unless a direct OBJ replacement requires v3."""
    # Keep decoding, replacement and serialization inside the same fallback boundary
    with dynamic_boundary:
        doc = rbx.Document.read(bin_data)
        replaced = csg.replace_mesh(doc, obj_path, version=3 if prefer_v3 else None)
        result = doc.to_rbxm()
    log_buffer.log(
        'SolidModel',
        f'Injected CSGMDL v{replaced.version} into {format_count(replaced.roots, "root")}',
    )
    return result


def is_csgmdl_bin(path: Path) -> bool:
    """Check whether a binary replacement has an injectable CSG surface."""
    try:
        with dynamic_boundary:
            # The prefix check turns away other assets before the full read
            return asset.classify(path) in {
                asset.AssetKind.RBXM,
                asset.AssetKind.RBXL,
            } and csg.has_mesh(rbx.Document.read(path))
    except BEST_EFFORT_ERRORS:
        return False


def to_obj(path: Path, context: str) -> Path | None:
    """Log a failed conversion and let the router fall back to the original asset."""
    try:
        with dynamic_boundary:
            return conversions.obj_intermediary(path)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{context}: {path.name} → OBJ failed: {exc}')
        return None
