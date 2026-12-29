//! Roblox CSG meshes: the masked CSGMDL v2 to v5 blobs a SolidModel stores
//! in its `MeshData` property, their conversion to and from Wavefront OBJ,
//! and the SolidModel documents around them
//!
//! ```
//! use libfleasion::csg::{self, CsgMesh};
//!
//! let data = csg::obj_to_csgmdl("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", 5)?;
//! assert_eq!(csg::version(&data), Some(5));
//! assert_eq!(CsgMesh::read(&data)?.indices, [0, 1, 2]);
//! # Ok::<(), libfleasion::mesh::MeshError>(())
//! ```
//!
//! OBJ input is a [`TextSource`], text or a file. Errors are
//! [`MeshError`](crate::mesh::MeshError)s, shared with the mesh area. With
//! the `python` feature, this is also `libfleasion.csg`.

mod model;
mod obj;
#[cfg(feature = "python")]
pub(crate) mod python;
#[cfg(test)]
mod tests;
mod v5;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use crate::mesh::{Invalid, Mesh, Reader, Result};
use crate::source::TextSource;

pub use model::{
    Decomposition, MeshReplacement, VisualMesh, child_document, decompose, decompose_to, has_mesh,
    mesh_intermediary, replace_mesh, visual_mesh,
};
pub use obj::{MATERIALS, Part, multi_obj};

/// The name a CSG mesh's OBJ object takes when its document names no
/// part
pub const DEFAULT_NAME: &str = "CSGMesh";

/// The size of the masked header: `CSGMDL`, then a `u32` version
const HEADER_SIZE: usize = 10;

/// The size of a v2 to v4 vertex record
const VERTEX_SIZE: usize = 84;

/// The 31-byte mask Roblox XORs over CSGMDL data, repeating. It is the
/// output of a C `rand` seeded with 1337, each value modulo 127
const KEY: [u8; 31] = {
    let mut key = [0; 31];
    let mut state = 1337u32;
    let mut index = 0;
    while index < key.len() {
        state = state.wrapping_mul(214013).wrapping_add(2531011);
        key[index] = (((state >> 16) & 0x7fff) % 127) as u8;
        index += 1;
    }
    key
};

/// One CSG vertex, with its texture coordinates in Roblox orientation, V
/// pointing down
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.csg", frozen, eq, get_all, from_py_object)
)]
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct CsgVertex {
    /// Position in object space
    pub position: [f64; 3],
    /// Surface normal in object space
    pub normal: [f64; 3],
    /// Red, green, blue and alpha
    pub color: [u8; 4],
    /// Four bytes after the color. The first is the `NormalId` Roblox
    /// generates planar texture coordinates from: 1 to 3 for the positive X,
    /// Y and Z faces, 4 to 6 for the negative ones
    pub extra: [u8; 4],
    /// Texture coordinates
    pub uv: [f64; 2],
    /// Texture coordinates of the stud texture
    pub studs: [f64; 2],
    /// Texture coordinates of decals
    pub decal: [f64; 2],
    /// The direction texture U increases in
    pub tangent: [f64; 3],
    /// Edge distances, the `edgeDist` field of Roblox's vertex record
    pub edges: [f64; 4],
}

/// The geometry of a CSG mesh, as vertices and a flat list of zero-based
/// triangle indices, split into submeshes by `boundaries`
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.csg", frozen))]
#[derive(Debug, Default)]
pub struct CsgMesh {
    /// Vertices in file order
    pub vertices: Vec<CsgVertex>,
    /// Triangles, three indices into `vertices` each
    pub indices: Vec<u32>,
    /// Where each submesh starts and ends in `indices`, from 0 to the
    /// length. The first submesh is the visible surface, and the rest hold
    /// physics data. Empty when the whole mesh is one surface
    pub boundaries: Vec<u32>,
    /// The CSGMDL version the mesh was read from, or 2 for a new mesh
    pub version: u32,
}

/// XORs Roblox's CSGMDL mask over the data, which both masks and unmasks it
pub fn xor_buffer(data: &mut [u8]) {
    for (byte, key) in data.iter_mut().zip(KEY.iter().cycle()) {
        *byte ^= key;
    }
}

/// The version of a CSGMDL blob, or `None` if it isn't one of version 2 to
/// 5. Only reads the header
pub fn version(data: &[u8]) -> Option<u32> {
    let mut header = *data.first_chunk::<HEADER_SIZE>()?;
    xor_buffer(&mut header);
    if &header[..6] != b"CSGMDL" {
        return None;
    }
    let version = Reader(&header[6..]).u32().ok()?;
    return (2..=5).contains(&version).then_some(version);
}

/// OBJ text or an OBJ file as a CSGMDL blob of the given version. Fails if
/// the OBJ has no faces
pub fn obj_to_csgmdl<'a>(text: impl Into<TextSource<'a>>, version: u32) -> Result<Vec<u8>> {
    let mesh = CsgMesh::from_obj(text)?;
    if mesh.indices.is_empty() {
        return Err(Invalid("OBJ produced no usable geometry"));
    }
    return mesh.encode(version);
}

impl CsgVertex {
    /// Reads one unmasked v2 to v4 vertex record
    pub fn read(data: &[u8]) -> Result<Self> {
        let mut record = Reader(data);
        return Ok(Self {
            position: record.floats()?,
            normal: record.floats()?,
            color: record.bytes()?,
            extra: record.bytes()?,
            uv: record.floats()?,
            studs: record.floats()?,
            decal: record.floats()?,
            tangent: record.floats()?,
            edges: record.floats()?,
        });
    }

    /// Appends the vertex as a v2 to v4 vertex record
    fn write(&self, out: &mut Vec<u8>) {
        write_floats(out, self.position);
        write_floats(out, self.normal);
        out.extend(self.color);
        out.extend(self.extra);
        write_floats(out, self.uv);
        write_floats(out, self.studs);
        write_floats(out, self.decal);
        write_floats(out, self.tangent);
        write_floats(out, self.edges);
    }
}

impl CsgMesh {
    /// Reads a CSGMDL blob. Version 5 meshes hold only their visible
    /// surface; earlier ones keep every submesh
    pub fn read(data: &[u8]) -> Result<Self> {
        let version = version(data).ok_or(Invalid("invalid CSGMDL header or version"))?;

        // Version 5 masks only the header
        if version == 5 {
            return v5::read(&data[HEADER_SIZE..]);
        }

        // Earlier versions mask everything, with 32 unused bytes after the
        // header
        let mut plain = data.to_vec();
        xor_buffer(&mut plain);
        let mut input = Reader(&plain[HEADER_SIZE..]);
        input.take(32)?;

        // The vertex table, with a stride that is always 84
        let vertex_count = input.count()?;
        if input.count()? != VERTEX_SIZE {
            return Err(Invalid("unexpected CSG vertex stride"));
        }
        let vertices = input
            .records(vertex_count, VERTEX_SIZE)?
            .as_chunks::<VERTEX_SIZE>()
            .0
            .iter()
            .map(|record| CsgVertex::read(record))
            .collect::<Result<_>>()?;

        // The index table, then the submesh boundaries in v3 and v4
        let index_count = input.u32()?;
        let indices = read_u32s(&mut input, index_count as usize)?;
        validate(vertex_count, &indices)?;
        let boundaries = read_boundaries(version, input, index_count)?;
        return Ok(Self {
            vertices,
            indices,
            boundaries,
            version,
        });
    }

    /// The mesh as a CSGMDL blob of the given version, from 2 to 5
    pub fn encode(&self, version: u32) -> Result<Vec<u8>> {
        if !(2..=5).contains(&version) {
            return Err(Invalid("unsupported CSGMDL version"));
        }
        validate(self.vertices.len(), &self.indices)?;
        let vertex_count =
            u32::try_from(self.vertices.len()).map_err(|_| Invalid("too many CSG vertices"))?;
        let index_count =
            u32::try_from(self.indices.len()).map_err(|_| Invalid("too many CSG indices"))?;
        let mut out = b"CSGMDL".to_vec();
        out.extend(version.to_le_bytes());

        // Version 5 masks the header alone, then appends its own layout
        if version == 5 {
            xor_buffer(&mut out);
            v5::write(self, &mut out, index_count)?;
            return Ok(out);
        }

        // Earlier versions have 32 unused bytes, then the vertex table
        out.extend([0; 32]);
        out.extend(vertex_count.to_le_bytes());
        out.extend((VERTEX_SIZE as u32).to_le_bytes());
        for vertex in &self.vertices {
            vertex.write(&mut out);
        }

        // The index table and boundaries, then the mask over all of it
        out.extend(index_count.to_le_bytes());
        out.extend(self.indices.iter().copied().flat_map(u32::to_le_bytes));
        if version >= 3 {
            self.write_boundaries(&mut out, version, index_count)?;
        }
        xor_buffer(&mut out);
        return Ok(out);
    }

    /// The submesh boundaries, empty or covering every index
    fn checked_boundaries(&self, index_count: u32) -> Result<&[u32]> {
        let boundaries = self.boundaries.as_slice();
        let spans_indices =
            boundaries.first() == Some(&0) && boundaries.last() == Some(&index_count);
        if !boundaries.is_empty() && !(boundaries.is_sorted() && spans_indices) {
            return Err(Invalid("invalid CSG submesh boundaries"));
        }
        return Ok(boundaries);
    }

    /// Appends the submesh boundaries: a counted list in v4, or the three
    /// fixed slots of v3, where unused slots repeat the index count
    fn write_boundaries(&self, out: &mut Vec<u8>, version: u32, index_count: u32) -> Result<()> {
        let boundaries = self.checked_boundaries(index_count)?;
        if version == 4 && !boundaries.is_empty() {
            out.extend((boundaries.len() as u32).to_le_bytes());
            out.extend(boundaries.iter().copied().flat_map(u32::to_le_bytes));
        } else {
            out.extend([0; 8]);
            for slot in 1..=3 {
                let boundary = boundaries.get(slot).unwrap_or(&index_count);
                out.extend(boundary.to_le_bytes());
            }
        }
        return Ok(());
    }
}

/// The `NormalId` of the side of a cube that a normal points at most
fn faced_side(normal: [f64; 3]) -> u8 {
    let mut axis = 0;
    for candidate in 1..3 {
        if normal[candidate].abs() > normal[axis].abs() {
            axis = candidate;
        }
    }
    let negative_offset = if normal[axis] < 0. { 3 } else { 0 };
    return axis as u8 + 1 + negative_offset;
}

/// Appends each value as a little-endian `f32`
fn write_floats(out: &mut Vec<u8>, values: impl IntoIterator<Item = f64>) {
    out.extend(
        values
            .into_iter()
            .flat_map(|value| (value as f32).to_le_bytes()),
    );
}

/// A table of `count` little-endian `u32`s
fn read_u32s(input: &mut Reader<'_>, count: usize) -> Result<Vec<u32>> {
    let records = input.records(count, 4)?;
    return Ok(records
        .as_chunks::<4>()
        .0
        .iter()
        .copied()
        .map(u32::from_le_bytes)
        .collect());
}

/// The submesh boundaries after the index table, as a list from 0 to
/// `index_count`. Version 4 usually counts its boundaries, but some v4
/// files use the v3 layout: two unused `u32`s and three fixed slots
fn read_boundaries(version: u32, mut input: Reader<'_>, index_count: u32) -> Result<Vec<u32>> {
    if version == 4
        && let Some(boundaries) = counted_boundaries(input, index_count)
    {
        return Ok(boundaries);
    }
    if version < 3 || input.0.len() < 20 {
        return Ok(Vec::new());
    }

    // Unused slots repeat the index count, which ends the list once
    input.take(8)?;
    let mut boundaries = vec![0, input.u32()?, input.u32()?, input.u32()?];
    while boundaries.last() == Some(&index_count) {
        boundaries.pop();
    }
    boundaries.push(index_count);
    if !boundaries.is_sorted() {
        return Err(Invalid("invalid CSG submesh boundaries"));
    }
    return Ok(boundaries);
}

/// The counted v4 boundaries, or `None` if the data doesn't read as a
/// sorted, counted list within `index_count`. The list may leave out its
/// first and last entry, which are added back
fn counted_boundaries(mut input: Reader<'_>, index_count: u32) -> Option<Vec<u32>> {
    let count = input.count().ok()?;
    let mut boundaries = read_u32s(&mut input, count).ok()?;
    if *boundaries.last()? > index_count || !boundaries.is_sorted() {
        return None;
    }

    if boundaries[0] != 0 {
        boundaries.insert(0, 0);
    }
    if boundaries.last() != Some(&index_count) {
        boundaries.push(index_count);
    }
    return Some(boundaries);
}

/// Fails unless the indices make whole triangles within `vertex_count`
fn validate(vertex_count: usize, indices: &[u32]) -> Result<()> {
    if !indices.len().is_multiple_of(3) {
        return Err(Invalid("incomplete CSG triangle"));
    }
    if indices.iter().any(|&index| index as usize >= vertex_count) {
        return Err(Invalid("invalid CSG vertex index"));
    }
    return Ok(());
}
