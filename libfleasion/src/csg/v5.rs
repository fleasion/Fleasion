//! The CSGMDL v5 layout: a separate stream per vertex attribute, then the
//! triangle indices as variable-width deltas. Only the header is masked

use super::{CsgMesh, CsgVertex, Invalid, Reader, Result, read_u32s, write_floats};

/// Reads the body of a v5 blob after its header. Keeps only the visible
/// surface, the first range the face markers name
pub(super) fn read(data: &[u8]) -> Result<CsgMesh> {
    let mut input = Reader(data);
    let attributes = Attributes::read(&mut input)?;

    // The face stream: how many indices it decodes to, and its byte size
    let index_count = input.count()?;
    let size = input.count()?;
    let encoded = input.take(size)?;

    // The markers that split the indices into submeshes
    let [marker_count] = input.bytes()?;
    let markers = read_u32s(&mut input, marker_count as usize)?;
    if markers.len() < 2
        || !markers.is_sorted()
        || markers.iter().any(|&marker| marker as usize > index_count)
    {
        return Err(Invalid("invalid Faces5 range markers"));
    }

    // Each index is a delta from the last, so the whole stream is decoded
    // before the visible range is cut out of it
    let indices = read_faces(Reader(encoded), index_count)?;
    let visible = &indices[markers[0] as usize..markers[1] as usize];
    return Ok(attributes.visible_mesh(visible));
}

/// Appends the body of a v5 blob. The mesh's submeshes become the ranges
/// the face markers name, so the first is still the visible one
pub(super) fn write(mesh: &CsgMesh, out: &mut Vec<u8>, index_count: u32) -> Result<()> {
    let vertices = &mesh.vertices;
    let count = u16::try_from(vertices.len())
        .map_err(|_| Invalid("CSGMDL v5 supports at most 65535 vertices"))?;
    if count == 0 {
        return Err(Invalid("empty CSGMDL v5 vertex table"));
    }

    // Each attribute stream starts with its count
    out.extend(count.to_le_bytes());
    write_floats(out, vertices.iter().flat_map(|vertex| vertex.position));
    write_directions(out, count, vertices.iter().map(|vertex| vertex.normal));
    out.extend(count.to_le_bytes());
    out.extend(vertices.iter().flat_map(|vertex| vertex.color));
    out.extend(count.to_le_bytes());
    out.extend(vertices.iter().map(normal_id));
    out.extend(count.to_le_bytes());
    write_floats(out, vertices.iter().flat_map(|vertex| vertex.uv));
    write_directions(out, count, vertices.iter().map(|vertex| vertex.tangent));
    let boundaries = mesh.checked_boundaries(index_count)?;
    return write_faces(out, &mesh.indices, index_count, boundaries);
}

/// The vertex attribute streams of a v5 body. Every stream but the
/// positions may be shorter than the positions, and missing values take a
/// default
struct Attributes<'a> {
    /// Positions, one per vertex
    positions: Vec<[f64; 3]>,
    /// Normals
    normals: Vec<[f64; 3]>,
    /// RGBA colors, borrowed from the body
    colors: &'a [[u8; 4]],
    /// `NormalId`s, borrowed from the body
    normal_ids: &'a [u8],
    /// Texture coordinates
    uvs: Vec<[f64; 2]>,
    /// Tangents
    tangents: Vec<[f64; 3]>,
}

impl<'a> Attributes<'a> {
    /// Reads the attribute streams at the start of a v5 body
    fn read(input: &mut Reader<'a>) -> Result<Self> {
        let count = input.u16()? as usize;
        if count == 0 {
            return Err(Invalid("empty CSGMDL v5 vertex table"));
        }
        let positions = (0..count)
            .map(|_| input.floats::<3>())
            .collect::<Result<Vec<_>>>()?;
        let normals = read_directions(input)?;

        // Colors and normal IDs are bytes, borrowed as they are
        let color_count = input.u16()? as usize;
        let colors = input.records(color_count, 4)?.as_chunks::<4>().0;
        let normal_id_count = input.u16()? as usize;
        let normal_ids = input.take(normal_id_count)?;

        let uv_count = input.u16()?;
        let uvs = (0..uv_count)
            .map(|_| input.floats())
            .collect::<Result<_>>()?;
        let tangents = read_directions(input)?;
        return Ok(Self {
            positions,
            normals,
            colors,
            normal_ids,
            uvs,
            tangents,
        });
    }

    /// The vertex at an index into the positions. v5 stores no stud or
    /// decal coordinates, so the studs repeat the texture coordinates and
    /// the decal coordinates are zero
    fn vertex(&self, index: usize) -> CsgVertex {
        let uv = self.uvs.get(index).copied().unwrap_or_default();
        let normal_id = self.normal_ids.get(index).copied().unwrap_or_default();
        return CsgVertex {
            position: self.positions[index],
            normal: self.normals.get(index).copied().unwrap_or([0., 1., 0.]),
            color: self
                .colors
                .get(index)
                .copied()
                .unwrap_or([127, 127, 127, 255]),
            extra: [normal_id, 0, 0, 0],
            uv,
            studs: uv,
            tangent: self.tangents.get(index).copied().unwrap_or([1., 0., 0.]),
            ..Default::default()
        };
    }

    /// The mesh made of the visible triangles. Triangles with two corners at
    /// one position are dropped, and the vertices left are renumbered in
    /// the order they're first used
    fn visible_mesh(&self, indices: &[u32]) -> CsgMesh {
        let positions = &self.positions;
        let count = positions.len();
        let mut mesh = CsgMesh {
            version: 5,
            ..Default::default()
        };

        // The new index of each vertex, by its index in the streams. Vertices
        // at one position across a texture seam stay separate
        let mut renumbered = vec![None; count];
        for triangle in indices.as_chunks::<3>().0 {
            let [a, b, c] = triangle.map(|index| index as usize);
            if a >= count
                || b >= count
                || c >= count
                || positions[a] == positions[b]
                || positions[b] == positions[c]
                || positions[c] == positions[a]
            {
                continue;
            }

            for corner in [a, b, c] {
                let index = renumbered[corner].get_or_insert_with(|| {
                    mesh.vertices.push(self.vertex(corner));
                    return mesh.vertices.len() as u32 - 1;
                });
                mesh.indices.push(*index);
            }
        }
        return mesh;
    }
}

/// A stream of unit vectors, each component a `u16` storing -1 to 1 as 0 to
/// 65534. The stream's byte size is skipped, as some writers get it wrong
fn read_directions(input: &mut Reader<'_>) -> Result<Vec<[f64; 3]>> {
    let count = input.u16()? as usize;
    input.u32()?;
    let mut directions = Vec::with_capacity(count);
    for _ in 0..count {
        let mut direction = [0.; 3];
        for component in &mut direction {
            let quantized = input.u16()?.wrapping_sub(0x7fff) as i16;
            *component = f64::from(quantized) / 32767.;
        }
        directions.push(direction);
    }
    return Ok(directions);
}

/// Appends a stream of unit vectors, as [`read_directions`] reads them
fn write_directions(out: &mut Vec<u8>, count: u16, directions: impl Iterator<Item = [f64; 3]>) {
    out.extend(count.to_le_bytes());
    out.extend((u32::from(count) * 6).to_le_bytes());
    for component in directions.flatten() {
        let quantized = (component.clamp(-1., 1.) * 32767.).round_ties_even() as i32;
        out.extend(((quantized + 32767) as u16).to_le_bytes());
    }
}

/// The `NormalId` of a vertex: its own if it has a valid one, or else the
/// face of a cube its normal points at most
fn normal_id(vertex: &CsgVertex) -> u8 {
    if (1..=6).contains(&vertex.extra[0]) {
        return vertex.extra[0];
    }
    let normal = vertex.normal;
    let mut axis = 0;
    for candidate in 1..3 {
        if normal[candidate].abs() > normal[axis].abs() {
            axis = candidate;
        }
    }
    let negative_offset = if normal[axis] < 0. { 3 } else { 0 };
    return axis as u8 + 1 + negative_offset;
}

/// The `count` indices in a face stream. Each is the last plus a signed
/// delta, wrapped to 23 bits. A lead byte under 128 is a 7-bit delta on its
/// own; otherwise its low 7 bits and the next two bytes make a big-endian
/// 23-bit delta
fn read_faces(mut input: Reader<'_>, count: usize) -> Result<Vec<u32>> {
    // Every index takes at least a byte
    if count > input.0.len() {
        return Err(Invalid("truncated Faces5 indices"));
    }

    let mut indices = Vec::with_capacity(count);
    let mut index = 0u32;
    for _ in 0..count {
        let [lead] = input.bytes()?;
        let delta = match lead {
            0..=63 => u32::from(lead),
            64..=127 => (i32::from(lead) - 128) as u32,
            _ => {
                let [middle, low] = input.bytes()?;
                u32::from_be_bytes([0, lead & 127, middle, low])
            }
        };
        index = index.wrapping_add(delta) & 0x7f_ffff;
        indices.push(index);
    }
    input.finish()?;
    return Ok(indices);
}

/// Appends a face stream, as [`read_faces`] reads it, followed by the
/// markers of its ranges: the submesh boundaries, or one visible range of
/// every index if there are none
fn write_faces(
    out: &mut Vec<u8>,
    indices: &[u32],
    index_count: u32,
    boundaries: &[u32],
) -> Result<()> {
    out.extend(index_count.to_le_bytes());
    let size_offset = out.len();
    out.extend([0; 4]);

    let mut previous = 0;
    for &index in indices {
        let delta = index as i32 - previous;
        previous = index as i32;
        if (-64..64).contains(&delta) {
            out.push((delta & 127) as u8);
        } else {
            let [_, high, middle, low] = delta.to_be_bytes();
            out.extend([high | 128, middle, low]);
        }
    }

    // The stream's size goes before it, now that it's known
    let size = u32::try_from(out.len() - size_offset - 4)
        .map_err(|_| Invalid("Faces5 stream too large"))?;
    out[size_offset..size_offset + 4].copy_from_slice(&size.to_le_bytes());

    let whole = [0, index_count];
    let markers = if boundaries.is_empty() {
        &whole
    } else {
        boundaries
    };
    let marker_count =
        u8::try_from(markers.len()).map_err(|_| Invalid("too many submeshes for CSGMDL v5"))?;
    out.push(marker_count);
    out.extend(markers.iter().copied().flat_map(u32::to_le_bytes));
    return Ok(());
}
