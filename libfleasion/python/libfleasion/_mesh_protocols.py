"""The contract every mesh shares, re-exported by ``libfleasion.mesh``.

These mirror the Rust ``MeshVertex`` and ``TriangleMesh`` traits.
``mesh.Mesh`` and ``csg.CsgMesh`` both satisfy `TriangleMesh`, so code that
only needs vertices, triangles, an OBJ or something to draw takes either. Both
protocols are runtime checkable, so ``isinstance`` works on them too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, overload, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Sequence
    from os import PathLike

    from .mesh import Geometry

__all__ = ['MeshVertex', 'TriangleMesh']


@runtime_checkable
class MeshVertex(Protocol):
    """A vertex of any mesh.

    Texture coordinates are left out: a FileMesh stores three with V up, and a
    CSG mesh two with V down.
    """

    __module__ = 'libfleasion.mesh'

    @property
    def position(self) -> list[float]:
        """Position in model space."""
        ...

    @property
    def normal(self) -> list[float]:
        """Surface normal in model space."""
        ...

    @property
    def color(self) -> bytes:
        """Red, green, blue and alpha."""
        ...


@runtime_checkable
class TriangleMesh[V: MeshVertex = MeshVertex](Protocol):
    """A mesh of vertices and the triangles between them.

    Satisfied by ``mesh.Mesh`` and ``csg.CsgMesh``, whose vertex types are
    ``mesh.Vertex`` and ``csg.CsgVertex``.
    """

    __module__ = 'libfleasion.mesh'

    @property
    def vertices(self) -> Sequence[V]:
        """Vertices in file order."""
        ...

    @property
    def faces(self) -> Sequence[Sequence[int]]:
        """Triangles, three indices into `vertices` each."""
        ...

    @property
    def vertex_count(self) -> int:
        """How many vertices the mesh has."""
        ...

    @property
    def face_count(self) -> int:
        """How many triangles the mesh has."""
        ...

    def geometry(self) -> Geometry:
        """Lay the mesh's triangles out as flat arrays, ready to draw."""
        ...

    @overload
    def to_obj(self, *, out: None = None) -> bytes: ...
    @overload
    def to_obj(self, *, out: str | PathLike[str]) -> None: ...
    def to_obj(self, *, out: str | PathLike[str] | None = None) -> bytes | None:
        """Write the mesh as OBJ, for viewing or editing elsewhere.

        With `out`, the OBJ is written there, creating missing directories,
        and None is returned.
        """
        ...
