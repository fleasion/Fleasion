"""Roblox CSG meshes: the masked CSGMDL blobs in a SolidModel's `MeshData`, their conversion to and from Wavefront OBJ, and SolidModel documents.

Errors are raised as `libfleasion.mesh.MeshError`. OBJ input is text, its
bytes, or an ``os.PathLike`` such as a ``pathlib.Path``, which Rust opens and
reads itself; bytes and files are decoded as UTF-8 with invalid sequences
replaced, a ``str`` is always text, and a path that can't be read raises the
matching ``OSError``. OBJ output is UTF-8 bytes. Every converter can write
its result to an ``out`` path instead of returning it.
"""

from collections.abc import Sequence
from typing import ClassVar, Self, final, overload

from . import mesh, rbx
from ._types import Path as _Path, Text as _Text

__all__ = [
    'CsgMesh',
    'CsgVertex',
    'Decomposition',
    'MeshReplacement',
    'VisualMesh',
    'child_document',
    'decompose',
    'decompose_to',
    'has_mesh',
    'mesh_intermediary',
    'obj_to_csgmdl',
    'replace_mesh',
    'version',
    'visual_mesh',
    'xor_buffer',
]

@final
class Decomposition:
    """A SolidModel's operations as OBJ, from `decompose`, and the material library it names.

    Compares equal to another decomposition with the same bytes. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @property
    def obj(self) -> bytes:
        """The operations as OBJ, an object per operation."""
    @property
    def mtl(self) -> bytes:
        """The material library: a solid grey union, with negative operations in translucent red."""

@final
class VisualMesh:
    """A SolidModel's visible surface, from `visual_mesh`, with the name to export it under."""

    @property
    def name(self) -> str:
        """The name of the model's first named root, or ``CSGMesh`` if no root has a name."""
    @property
    def mesh(self) -> CsgMesh:
        """The surface, without the faces Roblox hides. One shared object, not a copy."""
    @overload
    def to_obj(self, *, out: None = None) -> bytes:
        """Write the surface as OBJ, one object under `name` with a group per submesh.

        With `out`, the OBJ is written there, creating missing directories,
        and None is returned.
        """
    @overload
    def to_obj(self, *, out: _Path) -> None: ...

@final
class MeshReplacement:
    """What `replace_mesh` changed.

    Compares equal to another replacement with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, roots: int, version: int) -> Self: ...
    @property
    def roots(self) -> int:
        """How many root operations and unions were replaced."""
    @property
    def version(self) -> int:
        """The CSGMDL version written."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class CsgVertex:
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
    def read(data: bytes) -> CsgVertex:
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
class CsgMesh:
    """The geometry of a CSG mesh, as vertices and a flat list of zero-based triangle indices.

    Satisfies `libfleasion.mesh.TriangleMesh`, as `libfleasion.mesh.Mesh` does.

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
        cls, vertices: list[CsgVertex], indices: list[int], boundaries: list[int] | None = None
    ) -> Self: ...
    @staticmethod
    def read(data: bytes, *, visual_only: bool = False) -> CsgMesh:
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
    def from_obj(text: _Text) -> CsgMesh:
        """Read the geometry in OBJ text or an OBJ file, with a tangent computed for every vertex.

        Raises
        ------
        libfleasion.mesh.MeshError
            If a record is malformed or references past the end of a table.
        """
    @property
    def vertices(self) -> list[CsgVertex]:
        """Vertices in file order."""
    @property
    def indices(self) -> list[int]:
        """Triangles, three indices into `vertices` each, flattened."""
    @property
    def faces(self) -> list[list[int]]:
        """Triangles, three indices into `vertices` each, across every submesh."""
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
    @overload
    def encode(self, version: int, *, out: None = None) -> bytes:
        """Write the mesh as a masked CSGMDL blob of the given version, from 2 to 5.

        With `out`, the blob is written there, creating missing directories,
        and None is returned.

        Raises
        ------
        libfleasion.mesh.MeshError
            If the version is unsupported, an index is out of range, or the
            mesh is too large for it.
        """
    @overload
    def encode(self, version: int, *, out: _Path) -> None: ...
    @overload
    def to_obj(self, name: str = ..., *, out: None = None) -> bytes:
        """Write OBJ for viewing, as one object with a group per submesh.

        The object is named `name`, ``CSGMesh`` by default. Texture
        coordinates stay in Roblox orientation, and triangles with a repeated
        index are left out. With `out`, the OBJ is written there and None is
        returned.
        """
    @overload
    def to_obj(self, name: str = ..., *, out: _Path) -> None: ...
    def geometry(self) -> mesh.Geometry:
        """Lay the mesh's triangles out as flat arrays, ready to draw.

        Triangles that repeat a vertex are left out, as they are from `to_obj`.
        """
    @overload
    def intermediary(self, *, out: None = None) -> bytes:
        """Write OBJ to edit and import again, with V flipped to point up.

        With `out`, the OBJ is written there and None is returned.

        Raises
        ------
        libfleasion.mesh.MeshError
            If the mesh has no triangles.
        """
    @overload
    def intermediary(self, *, out: _Path) -> None: ...

@overload
def obj_to_csgmdl(text: _Text, version: int, *, out: None = None) -> bytes:
    """Convert OBJ text or an OBJ file to a masked CSGMDL blob of the given version.

    With `out`, the blob is written there, creating missing directories, and
    None is returned.

    Raises
    ------
    libfleasion.mesh.MeshError
        If the OBJ is malformed or has no faces.
    """

@overload
def obj_to_csgmdl(text: _Text, version: int, *, out: _Path) -> None: ...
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

def visual_mesh(document: rbx.Document) -> VisualMesh:
    """Read the visible surface of a SolidModel, named after its first named root.

    Raises
    ------
    libfleasion.mesh.MeshError
        If the document has no CSG mesh, or it is malformed.
    """

def decompose(document: rbx.Document, *, mtl_name: str = 'materials.mtl') -> Decomposition | None:
    """Write the operations in a SolidModel's `ChildData` as OBJ, each in place in the model.

    Parameters
    ----------
    document
        The SolidModel.
    mtl_name
        The file name the OBJ gives its material library. Positive operations
        use ``UnionMaterial`` and negative ones ``NegativePartMaterial``.

    Returns
    -------
    Decomposition | None
        The OBJ and its material library, or None if there are no operations
        with geometry.

    Raises
    ------
    libfleasion.mesh.MeshError
        If `ChildData` or an operation's mesh is malformed.
    """

def decompose_to(document: rbx.Document, path: _Path) -> bool:
    """Write the decomposed OBJ to `path` and its material library beside it.

    The library is named after `path`, with an ``.mtl`` extension. Missing
    directories are created.

    Parameters
    ----------
    document
        The SolidModel.
    path
        Where to write the OBJ.

    Returns
    -------
    bool
        Whether anything was written: False if there are no operations with
        geometry.

    Raises
    ------
    OSError
        If either file cannot be written.
    libfleasion.mesh.MeshError
        If `ChildData` or an operation's mesh is malformed.
    """

@overload
def mesh_intermediary(
    document: rbx.Document, *, roots_only: bool = True, out: None = None
) -> bytes:
    """Write the CSG mesh of the first operation or union as OBJ to edit and import again.

    Parameters
    ----------
    document
        A SolidModel, binary or XML.
    roots_only
        Look only at root instances.
    out
        A path to write the OBJ to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The OBJ, or None once it is written to `out`.

    Raises
    ------
    OSError
        If `out` cannot be written.
    libfleasion.mesh.MeshError
        If no operation or union has a CSG mesh, or it is malformed.
    """

@overload
def mesh_intermediary(document: rbx.Document, *, roots_only: bool = True, out: _Path) -> None: ...
def has_mesh(document: rbx.Document) -> bool:
    """Whether any root operation or union has a CSG mesh of a version this module reads."""

def replace_mesh(
    document: rbx.Document, text: _Text, *, version: int | None = None
) -> MeshReplacement:
    """Replace the geometry of every root operation and union with OBJ text or an OBJ file.

    Their color is reset to white so the OBJ's vertex colors show. On
    failure the document is left unchanged.

    Parameters
    ----------
    document
        The SolidModel, changed in place.
    text
        The OBJ text, or a path to an OBJ file.
    version
        The CSGMDL version to write. Defaults to the first root's, or else 3.

    Returns
    -------
    MeshReplacement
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
