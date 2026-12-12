//! What every mesh shares, a FileMesh's [`Mesh`] or a CSG mesh's
//! [`CsgMesh`](crate::csg::CsgMesh): vertices with a position, a normal and
//! a color, and triangles indexing them
//!
//! Code that only needs those works on either through [`TriangleMesh`]. In
//! Python, the same contract is the `libfleasion.mesh.TriangleMesh` and
//! `MeshVertex` protocols.

use super::geometry::Corner;
use super::{Geometry, Mesh, Result, Vertex};

/// A vertex of any mesh. Texture coordinates are left out: a FileMesh
/// stores three with V up, and a CSG mesh two with V down
pub trait MeshVertex {
    /// Position in model space
    fn position(&self) -> [f64; 3];
    /// Surface normal in model space
    fn normal(&self) -> [f64; 3];
    /// Red, green, blue and alpha
    fn color(&self) -> [u8; 4];
}

/// A mesh of vertices and the triangles between them
pub trait TriangleMesh {
    /// The kind of vertex the mesh holds
    type Vertex: MeshVertex;

    /// Vertices in file order
    fn vertices(&self) -> &[Self::Vertex];

    /// Triangles, as three indices into [`TriangleMesh::vertices`] each
    fn faces(&self) -> &[[u32; 3]];

    /// The mesh as OBJ, for viewing or editing elsewhere
    fn to_obj(&self) -> Result<Vec<u8>>;

    /// How many vertices the mesh has
    fn vertex_count(&self) -> usize {
        self.vertices().len()
    }

    /// How many triangles the mesh has
    fn face_count(&self) -> usize {
        self.faces().len()
    }

    /// The mesh's triangles, as flat arrays ready to draw. Triangles that
    /// reference a missing vertex, or repeat one, are left out
    fn geometry(&self) -> Geometry {
        let corners = self
            .vertices()
            .iter()
            .map(|vertex| Corner {
                position: vertex.position(),
                normal: Some(vertex.normal()),
                color: vertex.color(),
            })
            .collect();
        return Geometry::from_corners(corners, self.faces());
    }
}

impl MeshVertex for Vertex {
    fn position(&self) -> [f64; 3] {
        self.position
    }

    fn normal(&self) -> [f64; 3] {
        self.normal
    }

    fn color(&self) -> [u8; 4] {
        self.color
    }
}

impl TriangleMesh for Mesh {
    type Vertex = Vertex;

    fn vertices(&self) -> &[Vertex] {
        &self.vertices
    }

    fn faces(&self) -> &[[u32; 3]] {
        &self.faces
    }

    /// The mesh as OBJ, with vertex colors on the `v` records
    fn to_obj(&self) -> Result<Vec<u8>> {
        return Ok(self.obj(false));
    }
}
