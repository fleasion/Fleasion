//! Converting between CSG meshes and Wavefront OBJ text, including models
//! of several operations placed in world space

use std::fmt::Write;

use glam::{DVec2, DVec3};

use super::{CsgMesh, CsgVertex, DEFAULT_NAME, Invalid, Mesh, Result, validate};
use crate::mesh::{MeshVertex, TriangleMesh};
use crate::source::TextSource;

/// A CFrame: its translation, then the three rows of its rotation matrix
pub type Transform = [[f64; 3]; 4];

/// One operation of a SolidModel, for writing with [`multi_obj`]
pub struct Part<'a> {
    /// The name of the OBJ object
    pub name: String,
    /// Whether the operation subtracts from the union, which picks its
    /// material
    pub negative: bool,
    /// The operation's geometry, in its own space
    pub mesh: &'a CsgMesh,
    /// The CFrame that places the operation in the model, if it has one
    pub transform: Option<Transform>,
}

/// The material library [`multi_obj`]'s materials come from: a solid grey
/// union, with negative operations in translucent red
pub const MATERIALS: &str = "# Roblox CSG materials

newmtl UnionMaterial
Kd 0.639 0.636 0.647
d 1.0
illum 1

newmtl NegativePartMaterial
Kd 0.9 0.15 0.15
d 0.5
illum 1
";

/// OBJ with an object per part, each moved into model space and given a
/// material from the `mtl` library, [`MATERIALS`]: `UnionMaterial`, or
/// `NegativePartMaterial` for a negative part
pub fn multi_obj(parts: &[Part<'_>], mtl: &str) -> Result<Vec<u8>> {
    let mut out = format!(
        "# Exported from Roblox SolidModel CSG data (per-operation meshes)\n# Objects: {}\nmtllib {}\n\n",
        parts.len(),
        obj_name(mtl)
    );

    // OBJ references count across the whole file, not per object
    let mut offset = 0;
    for part in parts {
        let material = if part.negative {
            "NegativePartMaterial"
        } else {
            "UnionMaterial"
        };
        let _ = writeln!(out, "o {}\nusemtl {material}", obj_name(&part.name));
        part.mesh
            .write(&mut out, &part.name, part.transform.as_ref(), offset)?;
        offset += part.mesh.vertices.len();
        out.push('\n');
    }
    return Ok(out.into_bytes());
}

impl MeshVertex for CsgVertex {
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

impl TriangleMesh for CsgMesh {
    type Vertex = CsgVertex;

    fn vertices(&self) -> &[CsgVertex] {
        &self.vertices
    }

    /// Triangles, three indices into the vertices each, across every
    /// submesh
    fn faces(&self) -> &[[u32; 3]] {
        self.indices.as_chunks::<3>().0
    }

    /// OBJ for viewing, as one object named `CSGMesh`. See
    /// [`CsgMesh::to_named_obj`]
    fn to_obj(&self) -> Result<Vec<u8>> {
        return self.to_named_obj(DEFAULT_NAME);
    }
}

impl CsgMesh {
    /// The geometry in OBJ text or an OBJ file, with a tangent computed for
    /// every vertex
    pub fn from_obj<'a>(text: impl Into<TextSource<'a>>) -> Result<Self> {
        let mesh = Mesh::from_obj(text)?;
        let mut vertices: Vec<_> = mesh
            .vertices
            .into_iter()
            .map(|vertex| CsgVertex {
                position: vertex.position,
                normal: vertex.normal,
                color: vertex.color,
                extra: [1, 0, 0, 0],
                uv: [vertex.uv[0], 1. - vertex.uv[1]],
                ..Default::default()
            })
            .collect();

        // A vertex's tangent averages those of the triangles around it. The
        // OBJ reader splits vertices at texture seams, so seams stay sharp
        let mut sums = vec![DVec3::ZERO; vertices.len()];
        for face in &mesh.faces {
            let tangent = triangle_tangent(face.map(|index| &vertices[index as usize]));
            for &index in face {
                sums[index as usize] += tangent;
            }
        }
        for (vertex, sum) in vertices.iter_mut().zip(sums) {
            vertex.tangent = unit(sum).into();
        }

        return Ok(Self {
            vertices,
            indices: mesh.faces.into_flattened(),
            boundaries: Vec::new(),
            version: 2,
        });
    }

    /// Drops every submesh but the first, the visible surface
    pub fn retain_visual(&mut self) {
        if let Some(&end) = self.boundaries.get(1) {
            self.indices.truncate(end as usize);
        }
        self.boundaries.clear();
    }

    /// OBJ to edit and import again with [`CsgMesh::from_obj`], with V
    /// flipped to point up. Keeps every submesh. Fails if the mesh has no
    /// triangles
    pub fn intermediary(&self) -> Result<Vec<u8>> {
        validate(self.vertices.len(), &self.indices)?;
        if self.indices.is_empty() {
            return Err(Invalid("CSGMDL produced no usable geometry"));
        }

        let vertices = self.vertices.iter().map(|vertex| crate::mesh::Vertex {
            position: vertex.position,
            normal: vertex.normal,
            uv: [vertex.uv[0], 1. - vertex.uv[1], 0.],
            color: vertex.color,
            tangent: [0; 4],
        });
        let faces = self.indices.as_chunks::<3>().0;
        return Ok(crate::mesh::write_obj(vertices, faces, "CSGMDL", false));
    }

    /// OBJ for viewing, as one object named `name` with a group per
    /// submesh. Texture coordinates stay in Roblox orientation, and
    /// triangles with a repeated index are left out
    pub fn to_named_obj(&self, name: &str) -> Result<Vec<u8>> {
        let faces = self.indices.as_chunks::<3>().0;
        let kept = faces
            .iter()
            .filter(|&&face| has_distinct_indices(face))
            .count();
        let mut out = format!(
            "# Exported from Roblox SolidModel CSG data\n# Vertices: {}, Triangles: {kept}\n",
            self.vertices.len()
        );
        let skipped = faces.len() - kept;
        if skipped > 0 {
            let _ = writeln!(out, "# Filtered {skipped} degenerate triangles");
        }

        let _ = writeln!(out, "o {}\n", obj_name(name));
        self.write(&mut out, name, None, 0)?;
        return Ok(out.into_bytes());
    }

    /// Appends the mesh's `v`, `vn`, `vt` and `f` records, moved by the
    /// transform if there is one. Face references start after `offset`
    /// earlier vertices, and each submesh gets a group named after `name`
    fn write(
        &self,
        out: &mut String,
        name: &str,
        transform: Option<&Transform>,
        offset: usize,
    ) -> Result<()> {
        validate(self.vertices.len(), &self.indices)?;

        // Positions take the whole transform, normals only its rotation
        for vertex in &self.vertices {
            let [x, y, z] = apply(transform, vertex.position, true);
            let [r, g, b, _] = vertex.color.map(|channel| f64::from(channel) / 255.);
            let _ = writeln!(out, "v {x} {y} {z} {r:.6} {g:.6} {b:.6}");
        }
        for vertex in &self.vertices {
            let [x, y, z] = apply(transform, vertex.normal, false);
            let _ = writeln!(out, "vn {x} {y} {z}");
        }
        for vertex in &self.vertices {
            let [u, v] = vertex.uv;
            let _ = writeln!(out, "vt {u} {v}");
        }

        // Boundaries count indices, three to a triangle
        let faces = self.indices.as_chunks::<3>().0;
        if self.boundaries.len() < 2 {
            write_faces(out, faces, offset);
            return Ok(());
        }
        for (submesh, range) in self.boundaries.windows(2).enumerate() {
            let _ = writeln!(out, "g {}_submesh{submesh}", obj_name(name));
            let group = faces
                .get(range[0] as usize / 3..range[1] as usize / 3)
                .ok_or(Invalid("invalid OBJ submesh range"))?;
            write_faces(out, group, offset);
        }
        return Ok(());
    }
}

/// The tangent of a triangle: the direction its texture U increases in, or
/// +X when its texture coordinates don't span an area
fn triangle_tangent([a, b, c]: [&CsgVertex; 3]) -> DVec3 {
    let uv_ab = DVec2::from(b.uv) - DVec2::from(a.uv);
    let uv_ac = DVec2::from(c.uv) - DVec2::from(a.uv);
    let determinant = uv_ab.perp_dot(uv_ac);
    if determinant.abs() < 1e-10 {
        return DVec3::X;
    }
    let origin = DVec3::from(a.position);
    let edge_ab = DVec3::from(b.position) - origin;
    let edge_ac = DVec3::from(c.position) - origin;
    return unit((uv_ac.y * edge_ab - uv_ab.y * edge_ac) * determinant.recip());
}

/// The vector scaled to length 1, or +X if it is too short to have a
/// direction, as where opposing tangents cancel out
fn unit(vector: DVec3) -> DVec3 {
    let length = vector.length();
    if length < 1e-10 {
        return DVec3::X;
    }
    return vector / length;
}

/// Appends an `f` record per triangle, skipping any with a repeated index
fn write_faces(out: &mut String, faces: &[[u32; 3]], offset: usize) {
    for &face in faces {
        if !has_distinct_indices(face) {
            continue;
        }
        let [a, b, c] = face.map(|index| offset + index as usize + 1);
        let _ = writeln!(out, "f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}");
    }
}

/// Whether a triangle's indices all differ, so it isn't a line or a point
fn has_distinct_indices([a, b, c]: [u32; 3]) -> bool {
    return a != b && a != c && b != c;
}

/// A name made safe for an OBJ record, with line breaks as spaces
fn obj_name(name: &str) -> String {
    return name.replace(['\r', '\n'], " ");
}

/// A point or direction moved by the transform: rotated, then translated if
/// `translate` is set. Unchanged without a transform
fn apply(transform: Option<&Transform>, vector: [f64; 3], translate: bool) -> [f64; 3] {
    let Some(&[translation, rows @ ..]) = transform else {
        return vector;
    };
    return std::array::from_fn(|axis| {
        let rotated = DVec3::from(rows[axis]).dot(vector.into());
        if translate {
            rotated + translation[axis]
        } else {
            rotated
        }
    });
}
