"""Preview SolidModel surfaces and export complete models or individual operations."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Final

from libfleasion import csg, rbx
lazy from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from pathlib import Path

_MATERIALS: Final = """# Roblox CSG materials

newmtl UnionMaterial
Kd 0.639 0.636 0.647
d 1.0
illum 1

newmtl NegativePartMaterial
Kd 0.9 0.15 0.15
d 0.5
illum 1
"""
"""The MTL library of decomposed OBJs: a solid grey union with negative operations in translucent red."""


def convert_file(
    input_path: Path,
    output_path: Path,
    *,
    extract_child_data: bool = False,
    export_obj_mode: bool = False,
    decompose: bool = False,
) -> None:
    """Convert a SolidModel asset to binary, XML or Wavefront OBJ.

    Parameters
    ----------
    input_path
        Source RBXM or cached binary asset.
    output_path
        Destination whose extension selects the format.
    extract_child_data
        Export embedded operations as XML, filling only missing surfaces.
        A requested .rbxm path becomes .rbxmx when this option is enabled.
    export_obj_mode
        Force OBJ output regardless of the destination extension.
    decompose
        Export each operation with its transform and material when available.
    """
    doc = rbx.Document.read(input_path.read_bytes())
    suffix = output_path.suffix.lower()
    if export_obj_mode or suffix == '.obj':
        export_obj_from_doc(doc, output_path, decompose=decompose)
        return

    # Preserve the original binary when the caller wants the complete model
    if suffix == '.rbxm' and not extract_child_data:
        shutil.copy2(input_path, output_path)
        return
    if suffix not in {'.rbxm', '.rbxmx'}:
        msg = f'Unsupported output format: {suffix!r} (use .rbxm, .rbxmx, or .obj)'
        raise ValueError(msg)

    # Extracted operations may have new geometry, so write a fresh XML document
    if extract_child_data and suffix == '.rbxm':
        output_path = output_path.with_suffix('.rbxmx')
    xml = extracted_rbxmx(doc) if extract_child_data else doc.to_rbxmx()
    output_path.write_bytes(xml)


def extracted_rbxmx(doc: rbx.Document) -> bytes:
    """Export embedded operations with missing geometry filled from the combined surface."""
    child = csg.child_document(doc, fill_missing=True)
    return (child if child is not None else doc).to_rbxmx()


def solidmodel_obj(doc: rbx.Document) -> str:
    """Render the combined surface for previews and single-object exports."""
    name, mesh = csg.visual_mesh(doc)
    log_buffer.log(
        'SolidModel',
        f'Decoded CSGMDL v{mesh.version}: {mesh.vertex_count:,} vertices, '
        f'{mesh.face_count:,} faces (visual)',
    )
    return mesh.to_obj(name)


def export_obj_from_doc(doc: rbx.Document, output_path: Path, *, decompose: bool = False) -> None:
    """Export individual operations when available, otherwise use the combined surface."""
    if decompose:
        materials = output_path.with_suffix('.mtl')
        parts = csg.decompose(doc, materials.name)
        if parts is not None:
            materials.write_text(_MATERIALS, encoding='utf-8')
            output_path.write_text(parts, encoding='utf-8')
            return

    # Fall back to the combined surface when the asset has no usable child geometry
    output_path.write_text(solidmodel_obj(doc), encoding='utf-8')
