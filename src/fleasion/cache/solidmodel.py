"""SolidModel documents as previews and exports show them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.utils import log_buffer
lazy from libfleasion import csg

if TYPE_CHECKING:
    from libfleasion import mesh, rbx


def solidmodel_obj(document: rbx.Document) -> bytes:
    """Return the combined surface of a SolidModel as OBJ, for single-object exports."""
    name, surface = _visual_mesh(document)
    return surface.to_obj(name)


def solidmodel_geometry(document: rbx.Document) -> mesh.Geometry:
    """Return the combined surface of a SolidModel as triangles, for previews."""
    _, surface = _visual_mesh(document)
    return surface.geometry()


def _visual_mesh(document: rbx.Document) -> tuple[str, csg.CsgMesh]:
    """Decode a SolidModel's combined surface, logging its size."""
    name, surface = csg.visual_mesh(document)
    log_buffer.log(
        'SolidModel',
        f'Decoded CSGMDL v{surface.version}: {surface.vertex_count:,} vertices, '
        f'{surface.face_count:,} faces (visual)',
    )
    return name, surface


def extracted_rbxmx(document: rbx.Document) -> bytes:
    """Return a SolidModel's embedded operations as XML, missing geometry filled from the combined surface."""
    child = csg.child_document(document, fill_missing=True)
    return (child if child is not None else document).to_rbxmx()
