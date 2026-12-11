"""High-level converter from RBXM binary to .rbxm / .rbxmx / .obj formats.

Also handles extracting embedded ChildData from PartOperationAsset blobs
and injecting MeshData into child PartOperation instances.
"""

from __future__ import annotations

import logging
import shutil
from contextlib import suppress
from typing import TYPE_CHECKING, cast

from libfleasion import rbx
lazy from fleasion.utils.logging import log_buffer

from .csg_mesh import (
    CFrame,
    ObjMeshPart,
    export_obj,
    export_obj_multi,
    parse_csg_mesh_full,
)

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)


def _log_solidmodel_message(message: str) -> None:
    """Best-effort UI log mirroring the converter's existing logging behavior."""
    with suppress(ImportError, AttributeError):
        log_buffer.log('SolidModel', message)


def convert_file(
    input_path: Path,
    output_path: Path,
    *,
    extract_child_data: bool = False,
    export_obj_mode: bool = False,
    decompose: bool = False,
) -> None:
    """Convert a .bin / .rbxm file to .rbxm, .rbxmx, or .obj.

    Parameters
    ----------
    input_path
        Path to the input binary file.
    output_path
        Path for the output file. Format is inferred from the extension:
        - ``.rbxm`` copies the binary as-is (it already is valid RBXM).
        - ``.rbxmx`` deserializes and writes XML.
        - ``.obj`` extracts mesh data and exports as Wavefront OBJ.
    extract_child_data
        If True and the top-level object has a ChildData property containing
        an embedded RBXM, deserialize and convert that instead.  The top-level
        MeshData will be injected into the root PartOperation within the
        extracted ChildData.
    export_obj_mode
        If True, extract and decrypt MeshData and export as .obj.
    decompose
        If True (with OBJ export), export per-operation meshes (Union +
        NegativeParts) with CFrame transforms and materials.  If False
        (default), export the pre-computed final result.

    """
    raw = input_path.read_bytes()
    doc = deserialize_rbxm(raw)

    suffix = output_path.suffix.lower()

    # OBJ export mode
    if export_obj_mode or suffix == '.obj':
        _export_obj_from_doc(doc, output_path, decompose=decompose)
        return

    if extract_child_data:
        top_mesh_data = _get_top_level_mesh_data(doc)
        child_doc = _try_extract_child_data(doc)
        if child_doc is not None:
            log.info('Extracted embedded ChildData document')
            doc = child_doc
            # Inject the top-level MeshData into root PartOperations
            if top_mesh_data is not None:
                _inject_mesh_data(doc, top_mesh_data)

    if suffix == '.rbxmx':
        log.info('Writing RBXMX (XML) to %s', output_path)
        output_path.write_bytes(doc.to_rbxmx())
    elif suffix == '.rbxm':
        if not extract_child_data:
            log.info('Copying raw RBXM binary to %s', output_path)
            shutil.copy2(input_path, output_path)
        else:
            # When extracting child data, we need to write the modified
            # document as RBXMX (XML) since we may have injected MeshData
            # or the child data needs proper serialization.
            rbxmx_path = output_path.with_suffix('.rbxmx')
            log.info('Writing extracted ChildData as RBXMX to %s', rbxmx_path)
            rbxmx_path.write_bytes(doc.to_rbxmx())
    else:
        msg = f'Unsupported output format: {suffix!r} (use .rbxm, .rbxmx, or .obj)'
        raise ValueError(msg)

    log.info('Done: %s -> %s', input_path, output_path)


def deserialize_rbxm(data: bytes) -> rbx.Document:
    """Read raw RBXM or RBXMX bytes into a document."""
    return rbx.Document.read(data)


def _bytes_property(inst: rbx.Instance, name: str) -> bytes | None:
    """A property's value when it is non-empty bytes."""
    prop = inst.get_property(name)
    if prop is None or not isinstance(prop.value, bytes) or not prop.value:
        return None
    return prop.value


def _text_property(inst: rbx.Instance, name: str) -> str | None:
    """A property's value when it is text."""
    prop = inst.get_property(name)
    return prop.value if prop is not None and isinstance(prop.value, str) else None


# OBJ export helpers


def _export_obj_from_doc(
    doc: rbx.Document,
    output_path: Path,
    *,
    decompose: bool = False,
) -> None:
    """Extract MeshData from the document and export as OBJ.

    Default mode exports the pre-computed final Boolean result (top-level
    MeshData, visual-only sub-mesh).  With decompose=True, exports
    per-operation meshes from ChildData with CFrame transforms and materials.
    """
    if decompose:
        # Decomposed mode: per-operation meshes from ChildData
        child_doc = _try_extract_child_data(doc)
        if child_doc is not None:
            parts = _collect_mesh_parts(child_doc)
            if parts:
                log.info(
                    'Exporting %d per-operation meshes from ChildData (decomposed)',
                    len(parts),
                )
                obj_parts: list[ObjMeshPart] = []
                for name, class_name, mesh_bytes, cframe in parts:
                    result = parse_csg_mesh_full(mesh_bytes)
                    vertices = result.vertices
                    indices = result.indices

                    _log_solidmodel_message(
                        f'Detected SolidModel version: version {result.version}.00'
                    )

                    if result.submesh_boundaries and len(result.submesh_boundaries) > 1:
                        visual_end = result.submesh_boundaries[1]
                        total = len(indices)
                        indices = indices[:visual_end]
                        log.info(
                            '  %s (%s): %d vertices, %d/%d visual indices '
                            '(%d visual, skipped %d auxiliary)',
                            name,
                            class_name,
                            len(vertices),
                            len(indices),
                            total,
                            len(indices) // 3,
                            (total - len(indices)) // 3,
                        )
                        _log_solidmodel_message(
                            f'SolidModel part decoded: {len(vertices):,} vertices, '
                            f'{len(indices) // 3:,} faces (visual)'
                        )
                    else:
                        log.info(
                            '  %s (%s): %d vertices, %d indices (%d triangles)',
                            name,
                            class_name,
                            len(vertices),
                            len(indices),
                            len(indices) // 3,
                        )
                        _log_solidmodel_message(
                            f'SolidModel part decoded: {len(vertices):,} vertices, '
                            f'{len(indices) // 3:,} faces'
                        )

                    obj_parts.append(
                        ObjMeshPart(
                            name=name,
                            class_name=class_name,
                            vertices=vertices,
                            indices=indices,
                            cframe=cframe,
                        )
                    )
                export_obj_multi(obj_parts, output_path)
                return

    # Default mode: pre-computed final result from top-level MeshData
    mesh_data = _get_top_level_mesh_data(doc)
    if mesh_data is None:
        msg = 'No MeshData found in the document'
        raise ValueError(msg)

    result = parse_csg_mesh_full(mesh_data)
    vertices = result.vertices
    indices = result.indices

    _log_solidmodel_message(f'Detected SolidModel version: version {result.version}.00')

    # Use only the visual sub-mesh for v3/v4
    if result.submesh_boundaries and len(result.submesh_boundaries) > 1:
        visual_end = result.submesh_boundaries[1]
        total = len(indices)
        indices = indices[:visual_end]
        visual_face_count = len(indices) // 3
        log.info(
            'Exporting pre-computed result: %d vertices, %d/%d visual indices '
            '(%d visual, skipped %d auxiliary)',
            len(vertices),
            len(indices),
            total,
            visual_face_count,
            (total - len(indices)) // 3,
        )
        _log_solidmodel_message(
            f'SolidModel decoded: {len(vertices):,} vertices, {visual_face_count:,} faces (visual)'
        )
    else:
        log.info(
            'Exporting pre-computed result: %d vertices, %d indices (%d triangles)',
            len(vertices),
            len(indices),
            len(indices) // 3,
        )
        _log_solidmodel_message(
            f'SolidModel decoded: {len(vertices):,} vertices, {len(indices) // 3:,} faces'
        )

    obj_name = 'CSGMesh'
    for inst in doc.roots:
        name = _text_property(inst, 'Name')
        if name is not None:
            obj_name = name
            break

    export_obj(
        vertices,
        indices,
        output_path,
        object_name=obj_name,
    )


def _collect_mesh_parts(
    doc: rbx.Document,
) -> list[tuple[str, str, bytes, CFrame | None]]:
    """Collect (name, class_name, mesh_data, cframe) from all root PartOperations."""
    part_op_classes = {'UnionOperation', 'NegateOperation', 'PartOperation'}
    parts: list[tuple[str, str, bytes, CFrame | None]] = []

    for inst in doc.roots:
        if inst.class_name not in part_op_classes:
            continue
        mesh_data = _bytes_property(inst, 'MeshData')
        if mesh_data is None:
            continue
        name = _text_property(inst, 'Name') or inst.class_name

        # A CFrame property's value is the exact CFrame mapping csg_mesh
        # defines; the dict check is the runtime gate for the type checker
        cframe_prop = inst.get_property('CFrame')
        cframe: CFrame | None = None
        if cframe_prop is not None and cframe_prop.format == 'CFrame':
            cframe_value: object = cframe_prop.value
            if isinstance(cframe_value, dict):
                cframe = cast('CFrame', cframe_value)

        parts.append((name, inst.class_name, mesh_data, cframe))

    return parts


# MeshData extraction and injection


def _get_top_level_mesh_data(doc: rbx.Document) -> bytes | None:
    """Get the MeshData from the top-level PartOperationAsset."""
    # Roots first, then every other instance
    for inst in [*doc.roots, *doc.instances]:
        mesh_data = _bytes_property(inst, 'MeshData')
        if mesh_data is not None:
            return mesh_data
    return None


def _get_top_level_mesh_data_from_raw(raw: bytes) -> bytes | None:
    """Get the top-level MeshData from raw RBXM bytes."""
    return _get_top_level_mesh_data(rbx.Document.read(raw))


def _inject_mesh_data(doc: rbx.Document, mesh_data: bytes) -> None:
    """Inject MeshData into the root PartOperation instances.

    The ChildData RBXM typically contains UnionOperation and/or NegateOperation
    instances with empty MeshData. We inject the top-level MeshData into
    root instances that lack their own mesh data.

    If ALL root instances already have non-empty MeshData, we skip injection
    entirely — they already have their own valid data from the CDN/dictionary.
    """
    part_op_classes = {'UnionOperation', 'NegateOperation', 'PartOperation'}

    # First pass: check if any root operations need MeshData
    needs_injection: list[rbx.Instance] = []
    already_has_mesh: list[rbx.Instance] = []
    for inst in doc.roots:
        if inst.class_name in part_op_classes:
            existing = inst.get_property('MeshData')
            has_mesh = (
                existing is not None
                and isinstance(existing.value, (bytes, str))
                and len(existing.value) > 0
            )
            if has_mesh:
                already_has_mesh.append(inst)
            else:
                needs_injection.append(inst)

    # If ALL root operations already have MeshData, don't overwrite
    if already_has_mesh and not needs_injection:
        log.info(
            'All %d root PartOperations already have MeshData, skipping injection',
            len(already_has_mesh),
        )
        return

    # Inject into operations that need it
    injected = False
    for inst in needs_injection:
        inst.set_property('MeshData', 'BinaryString', mesh_data)
        log.info(
            'Injected MeshData (%d bytes) into %s',
            len(mesh_data),
            inst.class_name,
        )
        injected = True

    if not injected and not already_has_mesh:
        log.warning('Could not find any PartOperation instance to inject MeshData into')


# ChildData extraction (original + improved)


def _try_extract_child_data(doc: rbx.Document) -> rbx.Document | None:
    """If any root instance has a ChildData property with embedded RBXM, parse it."""
    # Roots first, then every other instance
    for inst in [*doc.roots, *doc.instances]:
        raw = _bytes_property(inst, 'ChildData')
        if raw is not None and raw[:8] == b'<roblox!':
            log.debug('Found embedded RBXM in ChildData (%d bytes)', len(raw))
            return rbx.Document.read(raw)
    return None


def _get_child_data_bytes(raw_file: bytes) -> bytes | None:
    """Extract the raw ChildData RBXM bytes from the top-level document."""
    for inst in rbx.Document.read(raw_file).instances:
        raw = _bytes_property(inst, 'ChildData')
        if raw is not None and raw[:8] == b'<roblox!':
            return raw
    return None


def export_obj_from_doc(doc: rbx.Document, output_path: Path, *, decompose: bool = False) -> None:
    """Public boundary for exporting an already-deserialized solid-model document."""
    _export_obj_from_doc(doc, output_path, decompose=decompose)


def get_top_level_mesh_data(doc: rbx.Document) -> bytes | None:
    """Public boundary for reading the top-level MeshData payload."""
    return _get_top_level_mesh_data(doc)


def get_top_level_mesh_data_from_raw(raw: bytes) -> bytes | None:
    """Public boundary for reading top-level MeshData from raw RBXM bytes."""
    return _get_top_level_mesh_data_from_raw(raw)


def inject_mesh_data(doc: rbx.Document, mesh_data: bytes) -> None:
    """Public boundary for injecting top-level MeshData into child operations."""
    _inject_mesh_data(doc, mesh_data)


def try_extract_child_data(doc: rbx.Document) -> rbx.Document | None:
    """Public boundary for parsing embedded ChildData when present."""
    return _try_extract_child_data(doc)


def get_child_data_bytes(raw_file: bytes) -> bytes | None:
    """Public boundary for reading embedded ChildData bytes from raw RBXM."""
    return _get_child_data_bytes(raw_file)
