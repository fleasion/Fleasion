//! Reading mesh geometry from each layout: the v1 text format, the
//! fixed-record v2 to v5 layouts and the chunked v6 and v7 layouts

use draco_core::{DecodeLimits, DecoderBuffer, GeometryAttributeType, MeshDecoder};

use super::{Invalid, MAX_SIZE, Mesh, MeshError, Reader, Result, Vertex, unwrap_mesh, version};
use crate::source::Source;

/// The version line of a mesh and the body after it, which may follow
/// either an LF or a CRLF line ending
pub(super) fn split(data: &[u8]) -> Result<(&str, &[u8])> {
    let header = version(data).ok_or(Invalid("unknown FileMesh version"))?;
    let rest = &data[12..];
    let body = rest
        .strip_prefix(b"\n")
        .or_else(|| rest.strip_prefix(b"\r\n"))
        .ok_or(Invalid("missing FileMesh header newline"))?;
    return Ok((header, body));
}

impl Mesh {
    /// The highest level of detail of a FileMesh. Skinning and facial
    /// animation data are skipped, not validated
    pub fn read<'a>(source: impl Into<Source<'a>>) -> Result<Self> {
        let data = source.into().read()?;
        let data = unwrap_mesh(&data)?;
        let (version, body) = split(&data)?;
        return geometry(version, body);
    }

    /// Keeps only the faces of the first level of detail, given the table of
    /// face offsets where each level starts
    fn keep_first_lod(&mut self, mut offsets: Reader<'_>) -> Result<()> {
        if offsets.0.len() < 8 {
            return Ok(());
        }
        let start = offsets.count()?;
        let end = offsets.count()?;
        if start > end || end > self.faces.len() {
            return Err(Invalid("invalid LOD face range"));
        }

        // An empty first level means the file lists every face at one level
        if start < end {
            self.faces.truncate(end);
            self.faces.drain(..start);
        }
        return Ok(());
    }
}

/// The geometry of a mesh body, read with the layout its version uses
pub(super) fn geometry(version: &str, body: &[u8]) -> Result<Mesh> {
    return match version {
        "version 6.00" | "version 7.00" => Chunks::read(body)?.geometry(version),
        _ if version.starts_with("version 1.") => text_geometry(body, version == "version 1.00"),
        _ => Ok(Fixed::read(version, body)?.mesh),
    };
}

/// The geometry of a v1 text body: a face count, then one line of `[x,y,z]`
/// triples with a position, normal and texture coordinate for each corner.
/// Version 1.00 stores positions at twice their size
fn text_geometry(body: &[u8], doubled: bool) -> Result<Mesh> {
    let invalid = || Invalid("invalid FileMesh v1 geometry");
    let mut lines = std::str::from_utf8(body).map_err(|_| invalid())?.lines();
    let face_count: usize = lines
        .next()
        .ok_or_else(invalid)?
        .trim()
        .parse()
        .map_err(|_| invalid())?;

    // The triples sit back to back with no enclosing array, which a JSON
    // stream reads one value at a time
    let line = lines.next().ok_or_else(invalid)?;
    let mut triples = serde_json::Deserializer::from_str(line).into_iter::<[f64; 3]>();
    let mut next_triple = || {
        triples
            .next()
            .and_then(|triple| triple.ok())
            .ok_or_else(invalid)
    };

    // Every face has three corners of its own, even where faces meet
    let mut mesh = Mesh::default();
    for _ in 0..face_count {
        let first = mesh.vertices.len() as u32;
        for _ in 0..3 {
            let position = next_triple()?.map(|axis| if doubled { axis * 0.5 } else { axis });
            let normal = next_triple()?;
            let [u, v, w] = next_triple()?;
            mesh.vertices.push(Vertex {
                position,
                normal,
                uv: [u, 1. - v, w],
                color: [255; 4],
                tangent: [0; 4],
            });
        }
        mesh.faces.push([first, first + 1, first + 2]);
    }

    // Anything left over means the face count is wrong
    if triples.next().is_some() {
        return Err(invalid());
    }
    return Ok(mesh);
}

/// A table of `count` binary vertices, 36 bytes each, or 40 with a color
fn vertices(input: &mut Reader<'_>, count: usize, stride: usize) -> Result<Vec<Vertex>> {
    if !matches!(stride, 36 | 40) {
        return Err(Invalid("invalid FileMesh vertex stride"));
    }
    let records = input.records(count, stride)?;
    return records
        .chunks_exact(stride)
        .map(|record| {
            let mut record = Reader(record);
            let position = record.floats()?;
            let normal = record.floats()?;
            let [u, v] = record.floats()?;
            let tangent = record.bytes()?;
            let color = if stride == 40 {
                record.bytes()?
            } else {
                [255; 4]
            };
            return Ok(Vertex {
                position,
                normal,
                uv: [u, 1. - v, 0.],
                color,
                tangent,
            });
        })
        .collect();
}

/// A table of `count` triangles of three `u32` indices, each checked
/// against the vertex count
fn faces(input: &mut Reader<'_>, count: usize, vertex_count: usize) -> Result<Vec<[u32; 3]>> {
    let records = input.records(count, 12)?;
    return records
        .as_chunks::<12>()
        .0
        .iter()
        .map(|record| {
            let mut record = Reader(record);
            let face = [record.u32()?, record.u32()?, record.u32()?];
            return validate(face, vertex_count);
        })
        .collect();
}

/// The face itself, or an error if it indexes past `vertex_count`
pub(super) fn validate(face: [u32; 3], vertex_count: usize) -> Result<[u32; 3]> {
    if face.iter().any(|&index| index as usize >= vertex_count) {
        return Err(Invalid("face references an invalid vertex"));
    }
    return Ok(face);
}

/// A fixed-record v2 to v5 mesh: its geometry, and the parts of the file
/// the rig reader still needs
pub(super) struct Fixed<'a> {
    /// The geometry, cut to the first level of detail
    pub mesh: Mesh,
    /// The header fields after the vertex and face counts. In v4 and v5
    /// these size the bone, subset and facial animation tables
    pub header: Reader<'a>,
    /// The skinning envelopes, one 8-byte record per vertex in a skinned
    /// mesh and empty otherwise
    pub envelopes: &'a [u8],
    /// Everything after the level of detail offsets: the bones, subsets and
    /// facial animation of a v4 or v5 mesh
    pub tail: Reader<'a>,
}

impl<'a> Fixed<'a> {
    /// Reads the geometry of a v2 to v5 body and leaves the rig tables
    /// unread
    pub fn read(version: &str, body: &'a [u8]) -> Result<Self> {
        let mut input = Reader(body);
        let header_size = (input.u16()? as usize)
            .checked_sub(2)
            .ok_or(Invalid("invalid mesh header size"))?;
        let mut header = Reader(input.take(header_size)?);

        // Versions 2 and 3 store their vertex stride, while v4 and v5 always
        // use 40 bytes. Version 3 also counts its levels of detail here
        let [stride, _] = header.bytes()?;
        let (stride, lod_count, skinned) = match version {
            "version 2.00" => (stride as usize, 0, false),
            "version 3.00" | "version 3.01" => {
                header.u16()?;
                (stride as usize, header.u16()?, false)
            }
            _ => (40, 0, true),
        };
        let vertex_count = header.count()?;
        let face_count = header.count()?;
        let (lod_count, bone_count) = if skinned {
            (header.u16()?, header.u16()?)
        } else {
            (lod_count, 0)
        };

        // A skinned mesh has one envelope per vertex between the vertices
        // and the faces
        let vertices = vertices(&mut input, vertex_count, stride)?;
        let envelope_count = if bone_count > 0 { vertex_count } else { 0 };
        let envelopes = input.records(envelope_count, 8)?;
        let faces = faces(&mut input, face_count, vertex_count)?;

        // The level of detail offsets follow the faces
        let mut mesh = Mesh { vertices, faces };
        mesh.keep_first_lod(Reader(input.records(lod_count as usize, 4)?))?;
        return Ok(Self {
            mesh,
            header,
            envelopes,
            tail: input,
        });
    }
}

/// The chunks of a v6 or v7 body this module reads, each a slice of the
/// body. Unknown chunks are skipped
#[derive(Default)]
pub(super) struct Chunks<'a> {
    /// The COREMESH chunk's version and payload: raw vertices and faces in
    /// version 1, a Draco stream in version 2
    core: Option<(u32, &'a [u8])>,
    /// The LODS payload, holding the face offset of each level of detail
    lods: Option<&'a [u8]>,
    /// The SKINNING chunk's version and payload
    pub skin: Option<(u32, &'a [u8])>,
    /// The FACS payload, starting with its own byte count
    pub facs: Option<&'a [u8]>,
}

impl<'a> Chunks<'a> {
    /// Splits a v6 or v7 body into its chunks, each an 8-byte name, a `u32`
    /// version and a `u32` size before the payload
    pub fn read(body: &'a [u8]) -> Result<Self> {
        let mut input = Reader(body);
        let mut chunks = Self::default();
        while !input.0.is_empty() {
            let name = input.take(8)?;
            let version = input.u32()?;
            let size = input.count()?;
            let data = input.take(size)?;
            match name {
                b"COREMESH" => chunks.core = Some((version, data)),
                b"LODS\0\0\0\0" if version == 1 => chunks.lods = Some(data),
                b"SKINNING" => chunks.skin = Some((version, data)),
                b"FACS\0\0\0\0" if version == 1 => chunks.facs = Some(data),
                _ => {}
            }
        }
        return Ok(chunks);
    }

    /// Whether the COREMESH chunk's version is valid in a mesh of this
    /// version. Only v7 allows Draco geometry
    pub fn matches_version(&self, version: &str) -> bool {
        return matches!(
            (version, self.core),
            ("version 6.00", Some((1, _))) | ("version 7.00", Some((1 | 2, _)))
        );
    }

    /// The geometry in the COREMESH chunk, cut to the first level of detail
    pub fn geometry(&self, version: &str) -> Result<Mesh> {
        let (core_version, core) = self.core.ok_or(Invalid("missing COREMESH"))?;
        if !self.matches_version(version) {
            return Err(Invalid("unsupported COREMESH version"));
        }

        // Both forms start with a count: of vertices in raw geometry, and of
        // bytes in a Draco stream
        let mut input = Reader(core);
        let count = input.count()?;
        let mut mesh = if core_version == 1 {
            let vertices = vertices(&mut input, count, 40)?;
            let face_count = input.count()?;
            let faces = faces(&mut input, face_count, count)?;
            input.finish()?;
            Mesh { vertices, faces }
        } else {
            if count != input.0.len() {
                return Err(Invalid("Draco size does not match chunk size"));
            }
            draco(input.0)?
        };

        // The LODS chunk has three bytes of header before its offset table
        if let Some(data) = self.lods.filter(|data| !data.is_empty()) {
            let mut input = Reader(data);
            input.take(3)?;
            let lod_count = input.count()?;
            mesh.keep_first_lod(Reader(input.records(lod_count, 4)?))?;
        }
        return Ok(mesh);
    }
}

/// The values of one optional Draco attribute with `width` components, in
/// point order. Roblox tags its attributes with unique IDs but sometimes
/// marks them generic, so the ID is tried before the attribute type
fn attribute(
    decoded: &draco_core::Mesh,
    unique_id: u32,
    kind: GeometryAttributeType,
    width: u8,
) -> Option<Vec<f32>> {
    let attribute = decoded
        .attribute_by_unique_id(unique_id)
        .filter(|attribute| attribute.num_components() == width)
        .or_else(|| {
            decoded
                .named_attribute(kind)
                .filter(|attribute| attribute.num_components() == width)
        })?;
    return Some(attribute.read_f32s(decoded.num_points(), width as usize));
}

/// The geometry in a Draco stream. Normals, texture coordinates and colors
/// are optional and fall back to zero, zero and opaque white
fn draco(data: &[u8]) -> Result<Mesh> {
    let limits = DecodeLimits::default()
        .with_max_points((MAX_SIZE / 40) as u64)
        .with_max_faces((MAX_SIZE / 12) as u64)
        .with_max_decoded_bytes(MAX_SIZE as u64);
    let mut buffer = DecoderBuffer::new(data).with_limits(limits);
    let mut decoded = draco_core::Mesh::new();
    MeshDecoder::new()
        .decode(&mut buffer, &mut decoded)
        .map_err(MeshError::Draco)?;
    let count = decoded.num_points();
    if count == 0 {
        return Err(Invalid("empty Draco mesh"));
    }

    // Positions are the one attribute a mesh cannot do without
    let positions = decoded
        .named_attribute(GeometryAttributeType::Position)
        .filter(|attribute| attribute.num_components() == 3)
        .ok_or(Invalid("missing Draco positions"))?
        .read_f32s(count, 3);
    let normals = attribute(&decoded, 1, GeometryAttributeType::Normal, 3);
    let uvs = attribute(&decoded, 2, GeometryAttributeType::TexCoord, 2);
    let colors = attribute(&decoded, 4, GeometryAttributeType::Color, 4);

    // Interleave the attributes into vertices, flipping V the same way the
    // binary layouts do
    let vertices = (0..count)
        .map(|point| {
            let normal = normals.as_ref().map_or([0.; 3], |normals| {
                std::array::from_fn(|axis| f64::from(normals[point * 3 + axis]))
            });
            let uv = uvs.as_ref().map_or([0.; 3], |uvs| {
                let u = f64::from(uvs[point * 2]);
                let v = f64::from(1. - uvs[point * 2 + 1]);
                return [u, v, 0.];
            });
            let color = colors.as_ref().map_or([255; 4], |colors| {
                std::array::from_fn(|channel| colors[point * 4 + channel] as u8)
            });
            return Vertex {
                position: std::array::from_fn(|axis| f64::from(positions[point * 3 + axis])),
                normal,
                uv,
                color,
                tangent: [0; 4],
            };
        })
        .collect();

    // Draco doesn't promise its faces stay within the points it decoded
    let faces = decoded
        .faces()
        .iter()
        .map(|face| validate(face.map(|index| index.0), count))
        .collect::<Result<_>>()?;
    return Ok(Mesh { vertices, faces });
}
