//! Triangles ready to draw: every triangle corner's position, normal and
//! color as flat `f32` arrays, which a viewer hands straight to OpenGL

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::{Result, TriangleMesh as _, decode, obj};
use crate::rbx::Color3;
use crate::source::{Source, TextSource};

/// A mesh as flat arrays of triangle corners, three per triangle, each
/// corner three `f32` positions, normals and 0 to 1 RGB colors
///
/// A corner takes its vertex's normal, or the triangle's own where the
/// vertex has none. Triangles that reference a vertex past the end, or
/// repeat one, are left out. Also `libfleasion.mesh.Geometry`.
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.mesh", frozen, eq))]
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Geometry {
    positions: Vec<f32>,
    normals: Vec<f32>,
    colors: Vec<f32>,
    vertex_count: usize,
    centroid: [f64; 3],
}

/// One vertex as a geometry draws it
#[derive(Clone, Copy)]
pub(crate) struct Corner {
    pub position: [f64; 3],
    /// The vertex's normal, or `None` to use the triangle's
    pub normal: Option<[f64; 3]>,
    pub color: [u8; 4],
}

impl Geometry {
    /// The highest level of detail of a FileMesh, from data or a file
    pub fn read<'a>(source: impl Into<Source<'a>>) -> Result<Self> {
        let data = source.into().read()?;
        let data = super::unwrap_mesh(&data)?;
        let (version, body) = decode::split(&data)?;
        return Ok(decode::geometry(version, body)?.geometry());
    }

    /// The geometry of OBJ text or an OBJ file. Corners without a normal
    /// take their triangle's
    pub fn from_obj<'a>(text: impl Into<TextSource<'a>>) -> Result<Self> {
        let (mesh, has_normal) = obj::read_obj(text)?;
        let corners = mesh
            .vertices
            .iter()
            .zip(has_normal)
            .map(|(vertex, named)| Corner {
                position: vertex.position,
                normal: named.then_some(vertex.normal),
                color: vertex.color,
            });
        return Ok(Self::from_corners(corners.collect(), &mesh.faces));
    }

    /// A white box of `size` centered on the origin, with flat faces
    pub fn cuboid(size: [f64; 3]) -> Self {
        let corners: Vec<Corner> = (0..8)
            .map(|index: usize| Corner {
                position: [0, 1, 2].map(|axis| {
                    let half = size[axis] / 2.;
                    if index & (1 << axis) == 0 {
                        -half
                    } else {
                        half
                    }
                }),
                normal: None,
                color: [255; 4],
            })
            .collect();

        // Each side's corners in order around it, wound to face outward
        let sides = [
            [0, 4, 6, 2],
            [1, 3, 7, 5],
            [0, 1, 5, 4],
            [2, 6, 7, 3],
            [0, 2, 3, 1],
            [4, 5, 7, 6],
        ];
        let faces: Vec<[u32; 3]> = sides
            .iter()
            .flat_map(|&[a, b, c, d]| [[a, b, c], [a, c, d]])
            .collect();
        return Self::from_corners(corners, &faces);
    }

    /// Geometry from the arrays another one holds, as the built-in rigs are
    /// baked: every corner's position, normal and color, the source mesh's
    /// vertex count and the centroid of its vertices
    pub(crate) fn from_arrays(
        positions: Vec<f32>,
        normals: Vec<f32>,
        colors: Vec<f32>,
        vertex_count: usize,
        centroid: [f64; 3],
    ) -> Self {
        return Self {
            positions,
            normals,
            colors,
            vertex_count,
            centroid,
        };
    }

    /// The mean of the source mesh's vertices, which the built-in rigs are
    /// baked with
    #[cfg(test)]
    pub(crate) fn centroid(&self) -> [f64; 3] {
        self.centroid
    }

    /// The geometry of vertices and the triangles indexing them
    pub(crate) fn from_corners(vertices: Vec<Corner>, faces: &[[u32; 3]]) -> Self {
        let mut geometry = Self {
            vertex_count: vertices.len(),
            centroid: centroid(&vertices),
            ..Self::default()
        };
        for &[a, b, c] in faces {
            let (Some(&first), Some(&second), Some(&third)) = (
                vertices.get(a as usize),
                vertices.get(b as usize),
                vertices.get(c as usize),
            ) else {
                continue;
            };
            if a == b || a == c || b == c {
                continue;
            }

            let face_normal = face_normal(first.position, second.position, third.position);
            for corner in [first, second, third] {
                geometry
                    .positions
                    .extend(corner.position.map(|value| value as f32));
                let normal = corner.normal.unwrap_or(face_normal);
                geometry.normals.extend(normal.map(|value| value as f32));
                let [r, g, b, _] = corner.color;
                geometry
                    .colors
                    .extend([r, g, b].map(|channel| f32::from(channel) / 255.));
            }
        }
        return geometry;
    }

    /// Every corner's position, `x, y, z`
    pub fn positions(&self) -> &[f32] {
        &self.positions
    }

    /// Every corner's normal, `x, y, z`, not necessarily of unit length
    pub fn normals(&self) -> &[f32] {
        &self.normals
    }

    /// Every corner's color, `r, g, b` from 0 to 1
    pub fn colors(&self) -> &[f32] {
        &self.colors
    }

    /// How many triangles there are
    pub fn triangle_count(&self) -> usize {
        self.positions.len() / 9
    }

    /// How many vertices the source mesh has, used or not
    pub fn vertex_count(&self) -> usize {
        self.vertex_count
    }
}

#[cfg_attr(feature = "python", pymethods)]
impl Geometry {
    /// The same triangles with every corner in one color
    pub fn with_color(&self, color: Color3) -> Self {
        let colors = [color.r, color.g, color.b].repeat(self.colors.len() / 3);
        return Self {
            colors,
            ..self.clone()
        };
    }

    /// The geometry moved so the source vertices' mean is at the origin,
    /// and scaled so it spans at most -1 to 1 on every axis, as a viewer
    /// frames a model
    pub fn normalized(&self) -> Self {
        let [cx, cy, cz] = self.centroid.map(|value| value as f32);
        let mut positions = self.positions.clone();
        for position in positions.as_chunks_mut::<3>().0 {
            *position = [position[0] - cx, position[1] - cy, position[2] - cz];
        }
        let extent = positions
            .iter()
            .fold(0f32, |extent, value| extent.max(value.abs()));
        if extent > 0. {
            for value in &mut positions {
                *value /= extent;
            }
        }
        return Self {
            positions,
            centroid: [0.; 3],
            ..self.clone()
        };
    }
}

/// The mean position of the vertices, or the origin without any
fn centroid(vertices: &[Corner]) -> [f64; 3] {
    if vertices.is_empty() {
        return [0.; 3];
    }
    let mut sum = [0.; 3];
    for vertex in vertices {
        for (total, value) in sum.iter_mut().zip(vertex.position) {
            *total += value;
        }
    }
    return sum.map(|total| total / vertices.len() as f64);
}

/// The unit normal of a triangle wound counterclockwise, or straight up
/// for one with no area
fn face_normal(a: [f64; 3], b: [f64; 3], c: [f64; 3]) -> [f64; 3] {
    let (u, v) = (sub(b, a), sub(c, a));
    let normal = [
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    ];
    let length = normal.iter().map(|value| value * value).sum::<f64>().sqrt();
    if length > 0. {
        return normal.map(|value| value / length);
    }
    return [0., 1., 0.];
}

/// `a - b`
fn sub(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}
