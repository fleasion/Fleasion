"""Mesh replacements: OBJ intermediaries and SolidModel CSG injection."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, Final

from fleasion.utils import format_count, log_buffer
lazy from fleasion.cache.tools.solidmodel_converter import mesh_intermediary
lazy from libfleasion import csg, rbx

from . import converters
from .boundary import BEST_EFFORT_ERRORS, dynamic_boundary

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.cache.tools.solidmodel_converter.mesh_intermediary import MeshFormat

_ZSTD_MAGIC: Final = b'\x28\xb5\x2f\xfd'
_GZIP_MAGIC: Final = b'\x1f\x8b'


def _decompress(data: bytes, *, log: bool = False) -> bytes:
    """Undo the zstd or gzip compression CDN payloads may carry."""
    if data[:4] == _ZSTD_MAGIC:
        data = converters.zstd_decompress(data)
        if log:
            log_buffer.log('CDN', f'Decompressed zstd CDN payload: {len(data)} bytes')
    elif data[:2] == _GZIP_MAGIC:
        data = gzip.decompress(data)
        if log:
            log_buffer.log('CDN', f'Decompressed gzip CDN payload: {len(data)} bytes')
    return data


def inject_obj_into_solidmodel(
    bin_data: bytes, obj_path: Path, *, prefer_v3: bool = False
) -> bytes:
    """Match the source mesh version unless a direct OBJ replacement requires v3."""
    data = _decompress(bin_data, log=True)
    text = obj_path.read_text(encoding='utf-8', errors='replace')

    # Keep decoding, replacement and serialization inside the same fallback boundary
    with dynamic_boundary:
        doc = rbx.Document.read(data)
        count, version = csg.replace_mesh(doc, text, version=3 if prefer_v3 else None)
        result = doc.to_rbxm()
    log_buffer.log('SolidModel', f'Injected CSGMDL v{version} into {format_count(count, "root")}')
    return result


def is_csgmdl_bin(path: Path) -> bool:
    """Check whether a binary replacement has an injectable CSG surface."""
    try:
        data = _decompress(path.read_bytes())
        with dynamic_boundary:
            return data.startswith(b'<roblox!') and csg.has_mesh(rbx.Document.read(data))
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
