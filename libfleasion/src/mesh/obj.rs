//! Converting between meshes and Wavefront OBJ text, and writing FileMesh v2

use std::collections::HashMap;
use std::fmt::Write;

use super::{Invalid, Mesh, MeshError, Result, Vertex, decode};
use crate::source::TextSource;

/// The first `N` fields as finite numbers. Fields past `N` are ignored
fn numbers<const N: usize>(fields: &[&str]) -> Option<[f64; N]> {
    let mut values = [0.; N];
    for (value, field) in values.iter_mut().zip(fields.get(..N)?) {
        *value = field
            .parse::<f64>()
            .ok()
            .filter(|number| number.is_finite())?;
    }
    return Some(values);
}

/// The zero-based index an OBJ reference names in a table of `len` entries.
/// Positive references count from 1, negative ones back from the end
fn index(field: &str, len: usize) -> Option<usize> {
    let reference = field.parse::<isize>().ok()?;
    if reference < 0 {
        return len.checked_add_signed(reference);
    }
    return (reference as usize)
        .checked_sub(1)
        .filter(|&index| index < len);
}

/// The table entries one face corner combines. Corners that share all three
/// share a vertex; a seam gives one position several vertices
#[derive(Hash, PartialEq, Eq)]
struct Corner {
    /// Index into the positions
    position: usize,
    /// Index into the texture coordinates, if the corner names one
    uv: Option<usize>,
    /// Index into the normals, if the corner names one
    normal: Option<usize>,
}

/// A mesh being built from OBJ records
#[derive(Default)]
struct ObjBuilder {
    /// The `v` records, each a position and its RGBA color
    positions: Vec<([f64; 3], [u8; 4])>,
    /// The `vn` records
    normals: Vec<[f64; 3]>,
    /// The `vt` records
    uvs: Vec<[f64; 2]>,
    /// The vertex each distinct corner has become
    vertices: HashMap<Corner, u32>,
    /// Whether each vertex's corner named a normal, rather than facing up
    /// for want of one
    has_normal: Vec<bool>,
    /// The vertices and triangles so far
    mesh: Mesh,
}

impl ObjBuilder {
    /// Adds a `v` record: a position, then an optional RGB color as either
    /// 0 to 1 or 0 to 255
    fn add_position(&mut self, fields: &[&str]) -> Option<()> {
        let position = numbers(fields)?;
        let mut color = [255; 4];
        if fields.len() >= 6 {
            let rgb = numbers::<3>(&fields[3..])?;
            let scale = if rgb.iter().all(|&channel| channel <= 1.) {
                255.
            } else {
                1.
            };
            color[..3].copy_from_slice(&rgb.map(|channel| (channel * scale) as u8));
        }
        self.positions.push((position, color));
        return Some(());
    }

    /// The vertex for a `v/vt/vn` corner reference, added on first use
    fn vertex(&mut self, field: &str) -> Option<u32> {
        let mut parts = field.split('/');
        let position = index(parts.next()?, self.positions.len())?;
        let uv = match parts.next() {
            None | Some("") => None,
            Some(part) => Some(index(part, self.uvs.len())?),
        };
        let normal = match parts.next() {
            None | Some("") => None,
            Some(part) => Some(index(part, self.normals.len())?),
        };

        // A corner without a normal faces up, and one without texture
        // coordinates sits at the origin
        let named_normal = normal.is_some();
        let corner = Corner {
            position,
            uv,
            normal,
        };
        let vertex = self.vertices.entry(corner).or_insert_with(|| {
            let (position, color) = self.positions[position];
            let [u, v] = uv.map_or([0.; 2], |uv| self.uvs[uv]);
            let normal = normal.map_or([0., 1., 0.], |normal| self.normals[normal]);
            self.mesh.vertices.push(Vertex {
                position,
                normal,
                uv: [u, v, 0.],
                color,
                tangent: [0; 4],
            });
            self.has_normal.push(named_normal);
            return self.mesh.vertices.len() as u32 - 1;
        });
        return Some(*vertex);
    }

    /// Adds an `f` record, split into a fan of triangles around its first
    /// corner, which keeps the polygon's winding
    fn add_face(&mut self, fields: &[&str]) -> Option<()> {
        let [first, second, rest @ ..] = fields else {
            return None;
        };
        let first = self.vertex(first)?;
        let mut previous = self.vertex(second)?;
        for field in rest {
            let current = self.vertex(field)?;
            self.mesh.faces.push([first, previous, current]);
            previous = current;
        }
        return Some(());
    }
}

/// The mesh in OBJ text or an OBJ file, and whether each of its vertices
/// came from a corner that named a normal. Comments, groups, materials and
/// other records this module has no use for are skipped
pub(super) fn read_obj<'a>(text: impl Into<TextSource<'a>>) -> Result<(Mesh, Vec<bool>)> {
    let text = text.into().read()?;
    let mut builder = ObjBuilder::default();
    let mut fields = Vec::new();
    for (line_index, line) in text.lines().enumerate() {
        let error = || MeshError::Obj(line_index + 1);
        let content = line.split_once('#').map_or(line, |(content, _)| content);
        let mut parts = content.split_ascii_whitespace();
        let Some(kind) = parts.next() else {
            continue;
        };
        fields.clear();
        fields.extend(parts);
        match kind {
            "v" => builder.add_position(&fields).ok_or_else(error)?,
            "vn" => builder.normals.push(numbers(&fields).ok_or_else(error)?),
            "vt" => builder.uvs.push(numbers(&fields).ok_or_else(error)?),
            "f" if fields.len() >= 3 => builder.add_face(&fields).ok_or_else(error)?,
            _ => {}
        }
    }
    return Ok((builder.mesh, builder.has_normal));
}

impl Mesh {
    /// The geometry in OBJ text or an OBJ file. Comments, groups, materials
    /// and other records this module has no use for are skipped. A corner
    /// without a normal faces up
    pub fn from_obj<'a>(text: impl Into<TextSource<'a>>) -> Result<Self> {
        return read_obj(text).map(|(mesh, _)| mesh);
    }

    /// The mesh as a FileMesh v2, with 40-byte vertices that keep their
    /// colors and tangent bytes
    pub fn to_v2(&self) -> Result<Vec<u8>> {
        let mut out = b"version 2.00\n\x0c\0\x28\x0c".to_vec();
        for len in [self.vertices.len(), self.faces.len()] {
            let len = u32::try_from(len).map_err(|_| Invalid("mesh table too large"))?;
            out.extend(len.to_le_bytes());
        }

        // FileMesh texture coordinates have V pointing down
        for vertex in &self.vertices {
            let [u, v, _] = vertex.uv;
            let components = vertex.position.into_iter().chain(vertex.normal);
            for component in components.chain([u, 1. - v]) {
                out.extend((component as f32).to_le_bytes());
            }
            out.extend(vertex.tangent);
            out.extend(vertex.color);
        }

        for &face in &self.faces {
            for index in decode::validate(face, self.vertices.len())? {
                out.extend(index.to_le_bytes());
            }
        }
        return Ok(out);
    }

    /// The mesh as OBJ, with vertex colors on the `v` records
    pub fn to_obj(&self) -> Vec<u8> {
        return self.obj(false);
    }

    /// The mesh as OBJ text. `early` writes the format v1 meshes convert
    /// to: full-precision numbers, three texture components and no colors
    pub(super) fn obj(&self, early: bool) -> Vec<u8> {
        return write_obj(self.vertices.iter().copied(), &self.faces, "mesh", early);
    }
}

/// OBJ for vertices and triangles, with a header naming the `source`
/// format. Every corner uses one index into all three tables, as they are
/// written in vertex order. See [`Mesh::obj`] for `early`
pub(crate) fn write_obj(
    vertices: impl ExactSizeIterator<Item = Vertex> + Clone,
    faces: &[[u32; 3]],
    source: &str,
    early: bool,
) -> Vec<u8> {
    let mut out = format!(
        "# Converted from Roblox {source} format\n# Vertices: {}, Faces: {}\n\n",
        vertices.len(),
        faces.len()
    );

    // Positions, with the color as 0 to 1 RGB after them
    for vertex in vertices.clone() {
        let [x, y, z] = vertex.position;
        if early {
            let _ = writeln!(out, "v {x:?} {y:?} {z:?}");
        } else {
            let [r, g, b, _] = vertex.color.map(|channel| f64::from(channel) / 255.);
            let _ = writeln!(out, "v {x:.6} {y:.6} {z:.6} {r:.6} {g:.6} {b:.6}");
        }
    }

    // Normals
    out.push('\n');
    for vertex in vertices.clone() {
        let [x, y, z] = vertex.normal;
        if early {
            let _ = writeln!(out, "vn {x} {y} {z}");
        } else {
            let _ = writeln!(out, "vn {x:.6} {y:.6} {z:.6}");
        }
    }

    // Texture coordinates
    out.push('\n');
    for vertex in vertices {
        let [u, v, w] = vertex.uv;
        if early {
            let _ = writeln!(out, "vt {u} {v} {w}");
        } else {
            let _ = writeln!(out, "vt {u:.6} {v:.6} 0.0");
        }
    }

    // Faces, whose references count from 1
    out.push('\n');
    for face in faces {
        let [a, b, c] = face.map(|index| u64::from(index) + 1);
        let _ = writeln!(out, "f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}");
    }
    return out.into_bytes();
}
