"""Roblox CSG meshes: the masked CSGMDL blobs in a SolidModel's `MeshData`, their conversion to and from Wavefront OBJ, and SolidModel documents.

Errors are raised as `libfleasion.mesh.MeshError`.
"""

from collections.abc import Sequence
from typing import ClassVar, Self, final

from . import rbx

__all__ = [
    'Mesh',
    'Vertex',
    'child_document',
    'decompose',
    'from_obj',
    'has_mesh',
    'intermediary',
    'replace_mesh',
    'version',
    'visual_mesh',
    'xor_buffer',
]

@final
class Vertex:
    """One CSG vertex, with its texture coordinates in Roblox orientation, V pointing down.

    Compares equal to another vertex with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(
        cls,
        position: Sequence[float],
        normal: Sequence[float] = ...,
        color: Sequence[int] = ...,
        extra: Sequence[int] = ...,
        uv: Sequence[float] = ...,
        studs: Sequence[float] = ...,
        decal: Sequence[float] = ...,
        tangent: Sequence[float] = ...,
        edges: Sequence[float] = ...,
    ) -> Self:
        """Create a vertex. Unset fields face up, are opaque white and have a +X tangent."""
    @staticmethod
    def read(data: bytes) -> Vertex:
        """Read one unmasked v2 to v4 vertex record."""
    @property
    def position(self) -> list[float]:
        """Position in object space."""
    @property
    def normal(self) -> list[float]:
        """Surface normal in object space."""
    @property
    def color(self) -> bytes:
        """Red, green, blue and alpha."""
    @property
    def extra(self) -> bytes:
        """Four bytes after the color.

        The first is the `NormalId` Roblox generates planar texture
        coordinates from: 1 to 3 for the positive X, Y and Z faces, 4 to 6 for
        the negative ones.
        """
    @property
    def uv(self) -> list[float]:
        """Texture coordinates."""
    @property
    def studs(self) -> list[float]:
        """Texture coordinates of the stud texture."""
    @property
    def decal(self) -> list[float]:
        """Texture coordinates of decals."""
    @property
    def tangent(self) -> list[float]:
        """The direction texture U increases in."""
    @property
    def edges(self) -> list[float]:
        """Edge distances, the `edgeDist` field of Roblox's vertex record."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(
        self,
    ) -> tuple[
        list[float],
        list[float],
        bytes,
        bytes,
        list[float],
        list[float],
        list[float],
        list[float],
        list[float],
    ]: ...

@final
class Mesh:
    """The geometry of a CSG mesh, as vertices and a flat list of zero-based triangle indices.

    Parameters
    ----------
    vertices
        The vertices.
    indices
        Triangles, three indices into `vertices` each.
    boundaries
        Where each submesh starts and ends in `indices`, from 0 to its
        length. The first submesh is the visible surface.
    """

    def __new__(
        cls, vertices: list[Vertex], indices: list[int], boundaries: list[int] | None = None
    ) -> Self: ...
    @staticmethod
    def read(data: bytes, *, visual_only: bool = False) -> Mesh:
        """Read a CSGMDL blob.

        Parameters
        ----------
        data
            The masked blob, as a `MeshData` property holds it.
        visual_only
            Keep only the visible surface. Version 5 meshes only ever have
            that one.

        Raises
        ------
        libfleasion.mesh.MeshError
            If the blob is malformed or of an unknown version.
        """
    @staticmethod
    def from_obj(text: str) -> Mesh:
        """Read the geometry in OBJ text, with a tangent computed for every vertex.

        Raises
        ------
        libfleasion.mesh.MeshError
            If a record is malformed or references past the end of a table.
        """
    @property
    def vertices(self) -> list[Vertex]:
        """Vertices in file order."""
    @property
    def indices(self) -> list[int]:
        """Triangles, three indices into `vertices` each."""
    @property
    def boundaries(self) -> list[int]:
        """Where each submesh starts and ends in `indices`.

        Runs from 0 to the length of `indices`, and is empty when the whole
        mesh is one surface.
        """
    @property
    def version(self) -> int:
        """The CSGMDL version the mesh was read from, or 2 for a new mesh."""
    @property
    def vertex_count(self) -> int:
        """How many vertices the mesh has."""
    @property
    def face_count(self) -> int:
        """How many triangles the mesh has."""
    def encode(self, version: int) -> bytes:
        """Write the mesh as a masked CSGMDL blob of the given version, from 2 to 5.

        Raises
        ------
        libfleasion.mesh.MeshError
            If the version is unsupported, an index is out of range, or the
            mesh is too large for it.
        """
    def to_obj(self, name: str) -> str:
        """Write OBJ text for viewing, as one object with a group per submesh.

        Texture coordinates stay in Roblox orientation, and triangles with a
        repeated index are left out.
        """
    def intermediary(self) -> str:
        """Write OBJ text to edit and import again, with V flipped to point up.

        Raises
        ------
        libfleasion.mesh.MeshError
            If the mesh has no triangles.
        """

def from_obj(text: str, version: int) -> bytes:
    """Convert OBJ text to a masked CSGMDL blob of the given version.

    Raises
    ------
    libfleasion.mesh.MeshError
        If the OBJ is malformed or has no faces.
    """

def child_document(document: rbx.Document, *, fill_missing: bool = False) -> rbx.Document | None:
    """Read the embedded document in a SolidModel's `ChildData`.

    Parameters
    ----------
    document
        The SolidModel.
    fill_missing
        Give operations without geometry of their own a copy of the union's.

    Returns
    -------
    rbx.Document | None
        The operations the union was built from, or None if it has none.
    """

def visual_mesh(document: rbx.Document) -> tuple[str, Mesh]:
    """Read the visible surface of a SolidModel.

    Returns
    -------
    tuple[str, Mesh]
        The name of the first named root, or ``CSGMesh``, and the surface.

    Raises
    ------
    libfleasion.mesh.MeshError
        If the document has no CSG mesh, or it is malformed.
    """

def decompose(document: rbx.Document, mtl: str) -> str | None:
    """Write the operations in a SolidModel's `ChildData` as OBJ text, each in place in the model.

    Parameters
    ----------
    document
        The SolidModel.
    mtl
        The material library the OBJ names. Positive operations use
        ``UnionMaterial`` and negative ones ``NegativePartMaterial``.

    Returns
    -------
    str | None
        The OBJ text, or None if there are no operations with geometry.
    """

def intermediary(document: rbx.Document, *, roots_only: bool = True) -> str:
    """Write the CSG mesh of the first operation or union as OBJ text to edit and import again.

    Parameters
    ----------
    document
        A SolidModel, binary or XML.
    roots_only
        Look only at root instances.

    Raises
    ------
    libfleasion.mesh.MeshError
        If no operation or union has a CSG mesh, or it is malformed.
    """

def has_mesh(document: rbx.Document) -> bool:
    """Whether any root operation or union has a CSG mesh of a version this module reads."""

def replace_mesh(
    document: rbx.Document, text: str, *, version: int | None = None
) -> tuple[int, int]:
    """Replace the geometry of every root operation and union with OBJ text.

    Their color is reset to white so the OBJ's vertex colors show. On
    failure the document is left unchanged.

    Parameters
    ----------
    document
        The SolidModel, changed in place.
    text
        The OBJ text.
    version
        The CSGMDL version to write. Defaults to the first root's, or else 3.

    Returns
    -------
    tuple[int, int]
        How many roots changed, and the version written.

    Raises
    ------
    libfleasion.mesh.MeshError
        If the document has no root to replace, or the OBJ is malformed.
    """

def version(data: bytes) -> int | None:
    """The version of a CSGMDL blob, or None if it isn't one of version 2 to 5.

    Only reads the header.
    """

def xor_buffer(data: bytes) -> bytes:
    """XOR Roblox's CSGMDL mask over the data, which both masks and unmasks it."""
