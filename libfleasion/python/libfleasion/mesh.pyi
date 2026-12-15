"""Roblox FileMesh: reading every version, writing v2, converting to and from Wavefront OBJ, flat triangle arrays for viewers, and exporting skinned meshes as binary glTF.

Every reader takes the data itself or an ``os.PathLike`` such as a
``pathlib.Path``, which Rust opens and reads itself, and reads a mesh as
Roblox delivers it: after a CDN metadata header, compressed with Zstandard or
gzip, or neither. OBJ input is text, its bytes, or a path; a ``str`` is
always text, and bytes and files are decoded as UTF-8 with invalid sequences
replaced. OBJ output is UTF-8 bytes. A path that can't be read raises the
matching ``OSError``, such as ``FileNotFoundError``, except in `is_mesh` and
`is_rigged`, which return False. Every converter can write its result to an
``out`` path instead of returning it.
"""

from typing import ClassVar, final, overload

from . import rbx
from ._mesh_protocols import MeshVertex as MeshVertex, TriangleMesh as TriangleMesh
from ._types import Path as _Path, Source as _Source, Text as _Text

__all__ = [
    'Bone',
    'Geometry',
    'Influence',
    'Mesh',
    'MeshError',
    'MeshVertex',
    'RiggedMesh',
    'TriangleMesh',
    'Vertex',
    'export_glb',
    'is_mesh',
    'is_rigged',
    'obj_to_mesh',
    'to_obj',
]

class MeshError(ValueError):
    """A mesh, a CSG mesh or an OBJ document is malformed."""

@final
class Vertex:
    """One mesh vertex, with its texture coordinates in OBJ orientation.

    Compares equal to another vertex with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @property
    def position(self) -> list[float]:
        """Position in model space."""
    @property
    def normal(self) -> list[float]:
        """Surface normal in model space."""
    @property
    def uv(self) -> list[float]:
        """Texture coordinates with V pointing up.

        The third component is only nonzero in v1 meshes, which store one.
        """
    @property
    def color(self) -> bytes:
        """Red, green, blue and alpha, opaque white when the file has no colors."""
    @property
    def tangent(self) -> bytes:
        """The packed tangent bytes of a fixed-layout vertex."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class Mesh:
    """The highest level of detail of a mesh, as vertices and zero-based triangles indexing them.

    Satisfies `TriangleMesh`, as `libfleasion.csg.CsgMesh` does.
    """

    @property
    def vertices(self) -> list[Vertex]:
        """Vertices in file order."""
    @property
    def faces(self) -> list[list[int]]:
        """Triangles as three indices into `vertices`."""
    @property
    def vertex_count(self) -> int:
        """How many vertices the mesh has."""
    @property
    def face_count(self) -> int:
        """How many triangles the mesh has."""
    @staticmethod
    def read(source: _Source) -> Mesh:
        """Read the highest level of detail of a FileMesh.

        Skinning and facial animation data are skipped, not validated.

        Parameters
        ----------
        source
            The FileMesh, as data or a path.

        Raises
        ------
        MeshError
            If the mesh is malformed or of an unknown version.
        """
    @staticmethod
    def from_obj(text: _Text) -> Mesh:
        """Read the geometry in OBJ text or an OBJ file.

        Comments, groups, materials and other records with no use here are
        skipped.

        Raises
        ------
        MeshError
            If a record is malformed or references past the end of a table.
        """
    @overload
    def to_v2(self, *, out: None = None) -> bytes:
        """Write the mesh as a FileMesh v2, keeping vertex colors and tangent bytes.

        With `out`, the file is written there, creating missing directories,
        and None is returned.
        """
    @overload
    def to_v2(self, *, out: _Path) -> None: ...
    @overload
    def to_obj(self, *, out: None = None) -> bytes:
        """Write the mesh as OBJ, with vertex colors on the `v` records.

        With `out`, the OBJ is written there and None is returned.
        """
    @overload
    def to_obj(self, *, out: _Path) -> None: ...
    def geometry(self) -> Geometry:
        """Lay the mesh's triangles out as flat arrays, ready to draw."""

@final
class Geometry:
    """A mesh as flat arrays of triangle corners, ready for OpenGL.

    Each array holds three corners per triangle and three native-endian
    ``float32`` values per corner, so ``numpy.frombuffer(geometry.positions,
    numpy.float32).reshape(-1, 3)`` reads it. A corner takes its vertex's
    normal, or its triangle's where the vertex has none. Triangles that
    reference a missing vertex, or repeat one, are left out.
    """

    @property
    def positions(self) -> bytes:
        """Every corner's position, ``x, y, z``."""
    @property
    def normals(self) -> bytes:
        """Every corner's normal, ``x, y, z``, not necessarily of unit length."""
    @property
    def colors(self) -> bytes:
        """Every corner's color, ``r, g, b`` from 0 to 1."""
    @property
    def triangle_count(self) -> int:
        """How many triangles there are."""
    @property
    def vertex_count(self) -> int:
        """How many vertices the source mesh has, used or not."""
    @staticmethod
    def read(source: _Source) -> Geometry:
        """Read the triangles of a FileMesh's highest level of detail.

        Raises
        ------
        MeshError
            If the mesh is malformed or of an unknown version.
        """
    @staticmethod
    def from_obj(text: _Text) -> Geometry:
        """Read the triangles of OBJ text or an OBJ file.

        Polygons are split into fans, and corners without a ``vn`` reference
        take their triangle's normal.

        Raises
        ------
        MeshError
            If a record is malformed or references past the end of a table.
        """
    @staticmethod
    def cuboid(size: rbx.Vector3) -> Geometry:
        """Make a white box of `size` centered on the origin, with flat faces."""
    def with_color(self, color: rbx.Color3) -> Geometry:
        """Color every corner of the geometry the same.

        Returns
        -------
        Geometry
            The same triangles, with every corner in `color`.
        """
    def normalized(self) -> Geometry:
        """Frame the geometry as a viewer shows it.

        Returns
        -------
        Geometry
            The geometry moved so the source vertices' mean is at the
            origin, and scaled to span at most -1 to 1 on every axis.
        """
    def __eq__(self, other: object, /) -> bool: ...

@final
class Bone:
    """One joint of a skeleton, in its bind pose.

    Compares equal to another bone with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @property
    def name(self) -> str:
        """The joint's name."""
    @property
    def parent(self) -> int | None:
        """The index of the parent joint, or None for a root."""
    @property
    def lod_parent(self) -> int | None:
        """The index of the joint that stands in for this one at lower levels of detail, if any."""
    @property
    def culling_distance(self) -> float:
        """The camera distance past which the joint may be culled."""
    @property
    def world_cframe(self) -> rbx.CFrame:
        """The bind transform from joint space to model space, as Roblox's ``Bone.WorldCFrame``."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class Influence:
    """The joints that move one vertex, and how much each one counts.

    Compares equal to another influence with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    @property
    def joints(self) -> list[int]:
        """Indices into the skeleton's bones. Unused slots are 0, with weight 0."""
    @property
    def weights(self) -> list[float]:
        """The weight of each joint, summing to 1."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class RiggedMesh:
    """A skinned mesh: its geometry, its skeleton, and one influence per vertex."""

    @property
    def version(self) -> str:
        """The version line of the file, such as `version 4.01`."""
    @property
    def mesh(self) -> Mesh:
        """The highest level of detail, in the bind pose."""
    @property
    def bones(self) -> list[Bone]:
        """The skeleton's joints, in file order."""
    @property
    def influences(self) -> list[Influence]:
        """The joint weights of each vertex, in vertex order."""
    @property
    def has_facs(self) -> bool:
        """Whether the file has facial animation data."""
    @staticmethod
    def read(source: _Source) -> RiggedMesh | None:
        """Read the skinned mesh in a FileMesh.

        Parameters
        ----------
        source
            The FileMesh, as data or a path.

        Returns
        -------
        RiggedMesh | None
            The skinned mesh, or None if the mesh has no skeleton.

        Raises
        ------
        MeshError
            If the mesh or its skeleton is malformed.
        """

def is_mesh(source: _Source) -> bool:
    """Whether data or a file is a FileMesh of a version this module reads.

    Only checks the header.
    """

@overload
def to_obj(source: _Source, *, out: None = None) -> bytes:
    """Convert the highest level of detail of a FileMesh to OBJ.

    Parameters
    ----------
    source
        The FileMesh, as data or a path.
    out
        A path to write the OBJ to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The OBJ, or None once it is written to `out`.

    Raises
    ------
    MeshError
        If the mesh is malformed or of an unknown version.
    """

@overload
def to_obj(source: _Source, *, out: _Path) -> None: ...
@overload
def obj_to_mesh(text: _Text, *, out: None = None) -> bytes:
    """Convert OBJ text or an OBJ file to a FileMesh v2, keeping vertex colors.

    With `out`, the mesh is written there, creating missing directories,
    and None is returned.

    Raises
    ------
    MeshError
        If a record is malformed or references past the end of a table.
    """

@overload
def obj_to_mesh(text: _Text, *, out: _Path) -> None: ...
def is_rigged(source: _Source) -> bool:
    """Whether a FileMesh has a skeleton.

    Reads only the skeleton, not the geometry.
    """

@overload
def export_glb(source: _Source, *, out: None = None) -> bytes:
    """Convert a skinned FileMesh to a binary glTF 2.0 file.

    With `out`, the file is written there, creating missing directories,
    and None is returned.

    Raises
    ------
    MeshError
        If the mesh is malformed, has no skeleton or has no faces.
    """

@overload
def export_glb(source: _Source, *, out: _Path) -> None: ...
