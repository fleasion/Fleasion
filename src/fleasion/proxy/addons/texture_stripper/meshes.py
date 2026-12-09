"""Mesh replacements: OBJ intermediaries and SolidModel CSG injection."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, Final

from fleasion.utils import format_count, log_buffer

from . import converters
from .boundary import BEST_EFFORT_ERRORS

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.cache.tools.solidmodel_converter.rbxm.types import RbxDocument

_ZSTD_MAGIC: Final = b'\x28\xb5\x2f\xfd'
_GZIP_MAGIC: Final = b'\x1f\x8b'

# Root classes whose MeshData holds a CSG mesh
_INJECTABLE_CLASSES: Final = frozenset(
    {'PartOperationAsset', 'UnionOperation', 'NegateOperation', 'PartOperation'}
)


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


def _mesh_bytes(value: object) -> bytes:
    return value if isinstance(value, bytes) else bytes(str(value), 'latin-1')


def _injectable_mesh_versions(doc: RbxDocument) -> list[int | None]:
    """CSGMDL versions of each injectable root's MeshData, in root order."""
    versions: list[int | None] = []
    for root in doc.roots:
        if root.class_name not in _INJECTABLE_CLASSES:
            continue
        prop = root.properties.get('MeshData')
        if prop is None or not prop.value:
            versions.append(None)
            continue
        versions.append(converters.detect_csgmdl_version(_mesh_bytes(prop.value)))
    return versions


#
# SolidModel injection
#


def inject_obj_into_solidmodel(
    bin_data: bytes, obj_path: Path, *, prefer_v3: bool = False
) -> bytes:
    """Replace every injectable root's mesh in a SolidModel with an OBJ."""
    doc = converters.deserialize_rbxm(_decompress(bin_data, log=True))

    # Match the original's CSGMDL version unless a direct OBJ forces v3
    csg_version = 3
    if prefer_v3:
        log_buffer.log('SolidModel', 'Using forced CSGMDL v3 for direct OBJ replacement')
    else:
        versions = _injectable_mesh_versions(doc)
        if versions and versions[0] is not None:
            csg_version = versions[0]
            log_buffer.log('SolidModel', f'Detected original CSGMDL v{csg_version}')

    csg_bytes = converters.export_csg_mesh(obj_path, version=csg_version)
    injected = 0
    for root in doc.roots:
        if root.class_name not in _INJECTABLE_CLASSES:
            continue
        root.properties['MeshData'] = converters.make_rbx_property('MeshData', 'STRING', csg_bytes)
        root.properties['Color'] = converters.make_rbx_property(
            'Color', 'COLOR3UINT8', {'R': 255, 'G': 255, 'B': 255}
        )
        injected += 1

    if injected == 0:
        msg = f'No injectable root (roots: {[r.class_name for r in doc.roots]})'
        raise ValueError(msg)
    log_buffer.log('SolidModel', f'Injected CSGMDL into {format_count(injected, "root")}')
    return converters.write_rbxm(doc)


def is_csgmdl_bin(path: Path) -> bool:
    """Return whether a .bin file contains an injectable CSGMDL payload."""
    try:
        data = _decompress(path.read_bytes())
        if not converters.is_binary_rbxm(data):
            return False
        doc = converters.deserialize_rbxm(data)
        return any(version is not None for version in _injectable_mesh_versions(doc))
    except BEST_EFFORT_ERRORS:
        return False


#
# OBJ intermediaries
#


def mesh_to_obj(path: Path, context: str) -> Path | None:
    try:
        return converters.mesh_file_to_cached_obj(path)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{context}: .mesh->OBJ failed: {exc}')
        return None


def bin_to_obj(path: Path, context: str) -> Path | None:
    try:
        return converters.bin_file_to_cached_obj(path)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{context}: .bin->OBJ failed: {exc}')
        return None


def rbxmx_to_obj(path: Path, context: str) -> Path | None:
    try:
        return converters.rbxmx_file_to_cached_obj(path)
    except BEST_EFFORT_ERRORS as exc:
        log_buffer.log('Intermediary', f'{context}: .rbxmx->OBJ failed: {exc}')
        return None
