//! Reading the skeleton embedded in a v4 to v7 mesh: its bones, and the
//! joint weights of every vertex

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::decode::{self, Chunks, Fixed};
use super::{Invalid, MAX_SIZE, Mesh, Reader, Result, unwrap_mesh, version};
use crate::source::Source;
use crate::transform::Transform;

/// The size of a bone record: a name offset, two parent indices, a culling
/// distance, then a 3×3 rotation and a translation
const BONE_SIZE: usize = 60;

/// The size of a subset record, which maps a range of vertices to a palette
/// of up to 26 bones
const SUBSET_SIZE: usize = 72;

/// The size of a skinning envelope: four palette slots, then four byte
/// weights
const ENVELOPE_SIZE: usize = 8;

/// One joint of a skeleton, in its bind pose
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.mesh", frozen, eq, get_all)
)]
#[derive(Clone, Debug, PartialEq)]
pub struct Bone {
    /// The joint's name
    pub name: String,
    /// The index of the parent joint, or `None` for a root
    pub parent: Option<usize>,
    /// The index of the joint that stands in for this one at lower levels of
    /// detail, if any
    pub lod_parent: Option<usize>,
    /// The camera distance past which the joint may be culled
    pub culling_distance: f64,
    /// The bind transform from joint space to model space, as Roblox's
    /// `Bone.WorldCFrame`
    pub world_cframe: Transform,
}

/// The joints that move one vertex, and how much each one counts
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.mesh", frozen, eq, get_all)
)]
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Influence {
    /// Indices into the skeleton's bones. Unused slots are 0, with weight 0
    pub joints: [u16; 4],
    /// The weight of each joint, summing to 1
    pub weights: [f64; 4],
}

/// A skinned mesh: its geometry, its skeleton, and one influence per vertex
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.mesh", frozen, get_all)
)]
#[derive(Clone, Debug, PartialEq)]
pub struct RiggedMesh {
    /// The version line of the file, such as `version 4.01`
    pub version: String,
    /// The highest level of detail, in the bind pose
    pub mesh: Mesh,
    /// The skeleton's joints, in file order
    pub bones: Vec<Bone>,
    /// The joint weights of each vertex, in vertex order
    pub influences: Vec<Influence>,
    /// Whether the file has facial animation data
    pub has_facs: bool,
}

/// Whether a FileMesh has a skeleton. Reads only the skeleton, not the
/// geometry; a file that can't be read has none
pub fn is_rigged<'a>(source: impl Into<Source<'a>>) -> bool {
    let Ok(data) = source.into().read() else {
        return false;
    };
    let Ok(data) = unwrap_mesh(&data) else {
        return false;
    };
    let Ok((version, body)) = decode::split(&data) else {
        return false;
    };
    return match version {
        "version 4.00" | "version 4.01" | "version 5.00" => {
            fixed_bone_count(body).is_ok_and(|count| count > 0)
        }
        "version 6.00" | "version 7.00" => Chunks::read(body).is_ok_and(|chunks| {
            chunks.matches_version(version) && matches!(chunk_skin(&chunks), Ok(Some(_)))
        }),
        _ => false,
    };
}

impl RiggedMesh {
    /// The skinned mesh in a FileMesh, or `None` if it has no skeleton
    pub fn read<'a>(source: impl Into<Source<'a>>) -> Result<Option<Self>> {
        let data = source.into().read()?;
        let data = unwrap_mesh(&data)?;
        let Some(version) = version(&data) else {
            return Ok(None);
        };
        return match version {
            "version 4.00" | "version 4.01" | "version 5.00" => {
                Self::fixed(version, decode::split(&data)?.1)
            }
            "version 6.00" | "version 7.00" => Self::chunked(version, decode::split(&data)?.1),
            _ => Ok(None),
        };
    }

    /// Reads a v4 or v5 body, where the bone tables follow the level of
    /// detail offsets and the header gives their sizes
    fn fixed(version: &str, body: &[u8]) -> Result<Option<Self>> {
        let is_v5 = version == "version 5.00";
        let header_size = if is_v5 { 32 } else { 24 };
        if Reader(body).u16()? != header_size {
            return Err(Invalid("unexpected mesh header size"));
        }
        let bone_count = fixed_bone_count(body)?;
        if bone_count == 0 {
            return Ok(None);
        }

        // The rest of the header sizes the bone name and subset tables
        let Fixed {
            mesh,
            mut header,
            envelopes,
            mut tail,
        } = Fixed::read(version, body)?;
        let names_size = header.count()?;
        let subset_count = header.u16()? as usize;
        header.take(2)?;

        // Bones, their names and the subsets follow in that order
        let bones = bones(tail.records(bone_count, BONE_SIZE)?, tail.take(names_size)?)?;
        let subsets = tail.records(subset_count, SUBSET_SIZE)?;
        let influences = influences(envelopes, subsets, bone_count)?;

        // Version 5 ends with a facial animation payload, sized in the header
        let has_facs = if is_v5 {
            let format = header.u32()?;
            let facs = tail.take(header.count()?)?;
            format != 0 && !facs.is_empty()
        } else {
            false
        };
        tail.finish()?;
        return Ok(Some(Self {
            version: version.to_owned(),
            mesh,
            bones,
            influences,
            has_facs,
        }));
    }

    /// Reads a v6 or v7 body. The skin is read first, so a static mesh
    /// returns before its geometry is decoded
    fn chunked(version: &str, body: &[u8]) -> Result<Option<Self>> {
        let chunks = Chunks::read(body)?;
        let Some((bones, influences)) = chunk_skin(&chunks)? else {
            return Ok(None);
        };

        // The FACS payload is checked for size, not decoded
        let has_facs = match chunks.facs {
            Some(facs) => {
                let mut input = Reader(facs);
                if input.count()? != input.0.len() {
                    return Err(Invalid("invalid FACS size"));
                }
                !input.0.is_empty()
            }
            None => false,
        };

        // The skin must cover exactly the vertices of the geometry
        let mesh = chunks.geometry(version)?;
        if influences.len() != mesh.vertices.len() {
            return Err(Invalid("skinning count does not match vertex count"));
        }
        return Ok(Some(Self {
            version: version.to_owned(),
            mesh,
            bones,
            influences,
            has_facs,
        }));
    }
}

/// The bone count of a v4 or v5 body, at byte 14 of its header
fn fixed_bone_count(body: &[u8]) -> Result<usize> {
    let mut header = Reader(body);
    header.take(14)?;
    return Ok(header.u16()? as usize);
}

/// The bones and influences in a SKINNING chunk, or `None` if it is absent
/// or has no bones
fn chunk_skin(chunks: &Chunks<'_>) -> Result<Option<(Vec<Bone>, Vec<Influence>)>> {
    let Some((version, data)) = chunks.skin else {
        return Ok(None);
    };
    if version != 1 {
        return Err(Invalid("unsupported SKINNING version"));
    }

    // The envelopes come first, but resolving them needs the tables after
    let mut input = Reader(data);
    let envelope_count = input.count()?;
    let envelopes = input.records(envelope_count, ENVELOPE_SIZE)?;

    // The bone records, then the string table their names point into
    let bone_count = input.count()?;
    if bone_count == 0 {
        return Ok(None);
    }
    let records = input.records(bone_count, BONE_SIZE)?;
    let names_size = input.count()?;
    let bones = bones(records, input.take(names_size)?)?;

    // The subsets end the chunk
    let subset_count = input.count()?;
    let subsets = input.records(subset_count, SUBSET_SIZE)?;
    let influences = influences(envelopes, subsets, bones.len())?;
    input.finish()?;
    return Ok(Some((bones, influences)));
}

/// The bones in a table of bone records, with their names looked up in the
/// string table. Fails on a parent index out of range or a cycle
fn bones(records: &[u8], names: &[u8]) -> Result<Vec<Bone>> {
    let count = records.len() / BONE_SIZE;
    if count > u16::MAX as usize {
        return Err(Invalid("too many bones"));
    }
    let parent = |index: u16| match index {
        u16::MAX => Ok(None),
        _ if (index as usize) < count => Ok(Some(index as usize)),
        _ => Err(Invalid("invalid bone parent")),
    };

    // Bones can share a name offset, so the copied names are capped as a
    // whole rather than per bone
    let mut bones = Vec::with_capacity(count);
    let mut names_budget = MAX_SIZE;
    for record in records.as_chunks::<BONE_SIZE>().0 {
        let mut record = Reader(record);
        let name = names
            .get(record.count()?..)
            .ok_or(Invalid("invalid bone name offset"))?;
        let end = memchr::memchr(0, name).ok_or(Invalid("unterminated bone name"))?;
        names_budget = names_budget
            .checked_sub(end)
            .ok_or(Invalid("bone names too large"))?;
        let name = std::str::from_utf8(&name[..end])
            .map_err(|_| Invalid("invalid bone name"))?
            .to_owned();

        // The hierarchy, then the bind pose as rotation rows and translation
        let parent_index = parent(record.u16()?)?;
        let lod_parent = parent(record.u16()?)?;
        let [culling_distance] = record.floats()?;
        let [r00, r01, r02, r10, r11, r12, r20, r21, r22, x, y, z] = record.floats()?;
        bones.push(Bone {
            name,
            parent: parent_index,
            lod_parent,
            culling_distance,
            world_cframe: Transform::from_components([
                x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22,
            ]),
        });
    }

    // A parent can come after its child, so cycles are only checked once
    // every bone is read
    validate_hierarchy(&bones)?;
    return Ok(bones);
}

/// Fails if following parents from any bone leads back to itself. Walks
/// each chain iteratively, marking bones with the chain that reached them,
/// so it stops at the first bone an earlier chain already cleared
fn validate_hierarchy(bones: &[Bone]) -> Result<()> {
    let mut reached_by = vec![None; bones.len()];
    for start in 0..bones.len() {
        let mut next = Some(start);
        while let Some(bone) = next {
            match reached_by[bone] {
                Some(chain) if chain == start => {
                    return Err(Invalid("bone hierarchy contains a cycle"));
                }
                Some(_) => break,
                None => {
                    reached_by[bone] = Some(start);
                    next = bones[bone].parent;
                }
            }
        }
    }
    return Ok(());
}

/// A subset's bone palette: the global bone index of each palette slot, as
/// little-endian `u16`s
type Palette<'a> = &'a [[u8; 2]];

/// The influence of every vertex, from its envelope and the palette of the
/// subset it belongs to
fn influences(envelopes: &[u8], subsets: &[u8], bone_count: usize) -> Result<Vec<Influence>> {
    let envelopes = envelopes.as_chunks::<ENVELOPE_SIZE>().0;
    let palettes = palettes(subsets, envelopes.len(), bone_count)?;
    return envelopes
        .iter()
        .zip(palettes)
        .map(|(envelope, palette)| influence(envelope, palette))
        .collect();
}

/// The palette of each vertex, or `None` for a vertex in no subset. Fails
/// if subsets overlap or a palette names a bone that doesn't exist
fn palettes(
    subsets: &[u8],
    vertex_count: usize,
    bone_count: usize,
) -> Result<Vec<Option<Palette<'_>>>> {
    let mut palettes = vec![None; vertex_count];
    for record in subsets.as_chunks::<SUBSET_SIZE>().0 {
        // Skip the face range to the vertex range and the palette
        let mut record = Reader(&record[8..]);
        let start = record.count()?;
        let len = record.count()?;
        let palette_len = record.count()?;
        let palette = record.records(palette_len, 2)?.as_chunks::<2>().0;
        if palette
            .iter()
            .any(|&bone| u16::from_le_bytes(bone) as usize >= bone_count)
        {
            return Err(Invalid("subset references an invalid bone"));
        }

        // Every vertex in the range reads its envelope through this palette
        let range = palettes
            .get_mut(start..start.saturating_add(len))
            .ok_or(Invalid("invalid subset vertex range"))?;
        for slot in range {
            if slot.replace(palette).is_some() {
                return Err(Invalid("subset vertex ranges overlap"));
            }
        }
    }
    return Ok(palettes);
}

/// The influence of one envelope, its palette slots resolved to bones. A
/// bone listed twice counts once with the summed weight, and the weights
/// are scaled to sum to 1
fn influence(envelope: &[u8; ENVELOPE_SIZE], palette: Option<Palette<'_>>) -> Result<Influence> {
    let mut joints = [0; 4];
    let mut weights = [0.; 4];
    let mut used = 0;
    let mut total = 0.;
    let (slots, byte_weights) = envelope.split_at(4);
    for (&slot, &weight) in slots.iter().zip(byte_weights) {
        // An unused slot may hold any value, so it isn't looked up
        if weight == 0 {
            continue;
        }
        let bone = palette
            .and_then(|palette| palette.get(slot as usize))
            .ok_or(Invalid("invalid subset bone"))?;
        let joint = u16::from_le_bytes(*bone);

        // Merge into the joint's existing slot, or take the next free one
        let index = joints[..used]
            .iter()
            .position(|&existing| existing == joint)
            .unwrap_or(used);
        joints[index] = joint;
        used = used.max(index + 1);
        weights[index] += f64::from(weight);
        total += f64::from(weight);
    }

    // The byte weights don't always sum to 255, so divide by their sum
    if total == 0. {
        return Err(Invalid("vertex has no positive weights"));
    }
    return Ok(Influence {
        joints,
        weights: weights.map(|weight| weight / total),
    });
}
