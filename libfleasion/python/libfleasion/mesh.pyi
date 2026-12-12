"""Roblox FileMesh: reading every version, writing v2, converting to and from Wavefront OBJ, and exporting skinned meshes as binary glTF."""

from typing import ClassVar, final

__all__ = [
    'Bone',
    'Influence',
    'Mesh',
    'MeshError',
    'RiggedMesh',
    'Vertex',
    'export_glb',
    'from_obj',
    'is_mesh',
    'is_rigged',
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
    """The highest level of detail of a mesh, as vertices and zero-based triangles indexing them."""

    @property
    def vertices(self) -> list[Vertex]:
        """Vertices in file order."""
    @property
    def faces(self) -> list[list[int]]:
        """Triangles as three indices into `vertices`."""
    @staticmethod
    def read(data: bytes) -> Mesh:
        """Read the highest level of detail of a FileMesh.

        Skinning and facial animation data are skipped, not validated.

        Parameters
        ----------
        data
            The FileMesh, gzipped or not.

        Raises
        ------
        MeshError
            If the mesh is malformed or of an unknown version.
        """
    @staticmethod
    def from_obj(text: str) -> Mesh:
        """Read the geometry in OBJ text.

        Comments, groups, materials and other records with no use here are
        skipped.

        Raises
        ------
        MeshError
            If a record is malformed or references past the end of a table.
        """
    def to_v2(self) -> bytes:
        """Write the mesh as a FileMesh v2, keeping vertex colors and tangent bytes."""
    def to_obj(self) -> str:
        """Write the mesh as OBJ text, with vertex colors on the `v` records."""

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
    def world_matrix(self) -> list[float]:
        """The bind transform from joint space to model space, as a row-major 4 by 4 matrix."""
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
    def read(data: bytes) -> RiggedMesh | None:
        """Read the skinned mesh in a FileMesh.

        Parameters
        ----------
        data
            The FileMesh, gzipped or not.

        Returns
        -------
        RiggedMesh | None
            The skinned mesh, or None if the mesh has no skeleton.

        Raises
        ------
        MeshError
            If the mesh or its skeleton is malformed.
        """

def is_mesh(data: bytes) -> bool:
    """Whether the data is a FileMesh of a version this module reads, gzipped or not.

    Only checks the header.
    """

def to_obj(data: bytes) -> str:
    """Convert the highest level of detail of a FileMesh, gzipped or not, to OBJ text.

    Raises
    ------
    MeshError
        If the mesh is malformed or of an unknown version.
    """

def from_obj(text: str) -> bytes:
    """Convert OBJ text to a FileMesh v2, keeping vertex colors.

    Raises
    ------
    MeshError
        If a record is malformed or references past the end of a table.
    """

def is_rigged(data: bytes) -> bool:
    """Whether a FileMesh, gzipped or not, has a skeleton.

    Reads only the skeleton, not the geometry.
    """

def export_glb(data: bytes) -> bytes:
    """Convert a skinned FileMesh, gzipped or not, to a binary glTF 2.0 file.

    Raises
    ------
    MeshError
        If the mesh is malformed, has no skeleton or has no faces.
    """
