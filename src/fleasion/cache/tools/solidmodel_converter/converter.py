"""Preview SolidModel surfaces and export complete models or individual operations."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

from libfleasion import csg, rbx
lazy from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from pathlib import Path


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
    doc = rbx.Document.read(input_path)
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
    if extract_child_data:
        output_path.write_bytes(extracted_rbxmx(doc))
    else:
        doc.to_rbxmx(out=output_path)


def extracted_rbxmx(doc: rbx.Document) -> bytes:
    """Export embedded operations with missing geometry filled from the combined surface."""
    child = csg.child_document(doc, fill_missing=True)
    return (child if child is not None else doc).to_rbxmx()


def solidmodel_obj(doc: rbx.Document) -> bytes:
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
    if decompose and csg.decompose_to(doc, output_path):
        return

    # Fall back to the combined surface when the asset has no usable child geometry
    output_path.write_bytes(solidmodel_obj(doc))
