//! The binary model and place formats, `.rbxm` and `.rbxl`
//!
//! A file is a header and a sequence of chunks, each LZ4 or Zstandard
//! compressed or stored. INST chunks declare instances by class, PROP chunks
//! hold one property for every instance of a class, and PRNT links children
//! to parents. Integers and floats in property chunks are byte-interleaved.

use std::collections::{HashMap, HashSet};
use std::io::{self, Read};
use std::sync::Arc;

use md5::{Digest, Md5};

use super::budget::{Budget, INSTANCE_SIZE, VALUE_SIZE};
use super::shared_strings::SharedStrings;
use super::variant::{
    Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint, Content,
    CustomPhysicalProperties, EnumValue, Faces, Font, NumberRange, NumberSequence,
    NumberSequenceKeypoint, PhysicalProperties, Ray, Rect, SecurityCapabilities, UDim, UDim2,
    UniqueId, Vector2, Vector2int16, Vector3, Vector3int16,
};
use super::{
    Document, Format, Name, Properties, RawChunk, RawOwners, RawProperty, RbxError, Referent,
    Variant,
};
use crate::compression::{lz4, zstd};

/// The bytes every binary model or place starts with
pub const MAGIC: &[u8; 14] = b"<roblox!\x89\xff\x0d\x0a\x1a\x0a";

const HEADER_SIZE: usize = 32;

/// The largest decompressed chunk accepted
const MAX_CHUNK_SIZE: usize = 1 << 30;

/// What a metadata entry takes while reading, besides its text: its place in
/// the list read, the document's and a map
const METADATA_ENTRY_SIZE: usize = 4 * size_of::<(String, String)>();

/// What a shared string takes, besides its data: the data's own allocation
/// and references to it
const SHARED_STRING_SIZE: usize = 4 * size_of::<Arc<[u8]>>();

/// Rotation matrices for the axis-aligned orientation IDs a CFrame may use
/// instead of storing its matrix
fn special_orientation(id: u8) -> Option<[[f32; 3]; 3]> {
    let rows: [f32; 9] = match id {
        0x02 => [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
        0x03 => [1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 1.0, 0.0],
        0x05 => [1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, -1.0],
        0x06 => [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, -1.0, 0.0],
        0x07 => [0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, -1.0],
        0x09 => [0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0],
        0x0a => [0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
        0x0c => [0.0, 0.0, -1.0, 1.0, 0.0, 0.0, 0.0, -1.0, 0.0],
        0x0d => [0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 1.0, 0.0, 0.0],
        0x0e => [0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0],
        0x10 => [0.0, -1.0, 0.0, 0.0, 0.0, -1.0, 1.0, 0.0, 0.0],
        0x11 => [0.0, 0.0, 1.0, 0.0, -1.0, 0.0, 1.0, 0.0, 0.0],
        0x14 => [-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0],
        0x15 => [-1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, 0.0],
        0x17 => [-1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 1.0],
        0x18 => [-1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, -1.0, 0.0],
        0x19 => [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
        0x1b => [0.0, 0.0, -1.0, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0],
        0x1c => [0.0, -1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, -1.0],
        0x1e => [0.0, 0.0, 1.0, -1.0, 0.0, 0.0, 0.0, -1.0, 0.0],
        0x1f => [0.0, 1.0, 0.0, 0.0, 0.0, -1.0, -1.0, 0.0, 0.0],
        0x20 => [0.0, 0.0, 1.0, 0.0, 1.0, 0.0, -1.0, 0.0, 0.0],
        0x22 => [0.0, -1.0, 0.0, 0.0, 0.0, 1.0, -1.0, 0.0, 0.0],
        0x23 => [0.0, 0.0, -1.0, 0.0, -1.0, 0.0, -1.0, 0.0, 0.0],
        _ => return None,
    };
    return Some([
        [rows[0], rows[1], rows[2]],
        [rows[3], rows[4], rows[5]],
        [rows[6], rows[7], rows[8]],
    ]);
}

fn quaternion_to_matrix([x, y, z, w]: [f32; 4]) -> [[f32; 3]; 3] {
    let (xx, yy, zz) = (x * x, y * y, z * z);
    let (xy, xz, yz) = (x * y, x * z, y * z);
    let (wx, wy, wz) = (w * x, w * y, w * z);
    return [
        [1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)],
        [2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)],
        [2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)],
    ];
}

// Reading

fn truncated() -> RbxError {
    RbxError::Malformed("binary data is truncated".to_owned())
}

/// A cursor over chunk data that fails, not panics, at the end
struct Reader<'a> {
    data: &'a [u8],
    offset: usize,
}

impl<'a> Reader<'a> {
    const fn new(data: &'a [u8]) -> Self {
        Self { data, offset: 0 }
    }

    fn bytes(&mut self, length: usize) -> Result<&'a [u8], RbxError> {
        let end = self.offset.checked_add(length).ok_or_else(truncated)?;
        let bytes = self.data.get(self.offset..end).ok_or_else(truncated)?;
        self.offset = end;
        return Ok(bytes);
    }

    fn array<const N: usize>(&mut self) -> Result<[u8; N], RbxError> {
        let mut array = [0; N];
        array.copy_from_slice(self.bytes(N)?);
        return Ok(array);
    }

    fn u8(&mut self) -> Result<u8, RbxError> {
        Ok(self.array::<1>()?[0])
    }

    fn u16(&mut self) -> Result<u16, RbxError> {
        Ok(u16::from_le_bytes(self.array()?))
    }

    fn i16(&mut self) -> Result<i16, RbxError> {
        Ok(i16::from_le_bytes(self.array()?))
    }

    fn u32(&mut self) -> Result<u32, RbxError> {
        Ok(u32::from_le_bytes(self.array()?))
    }

    fn f32(&mut self) -> Result<f32, RbxError> {
        Ok(f32::from_le_bytes(self.array()?))
    }

    fn f64(&mut self) -> Result<f64, RbxError> {
        Ok(f64::from_le_bytes(self.array()?))
    }

    /// A count of items, each at least `item_size` bytes, checked against
    /// what is left so a hostile count cannot make a huge allocation
    fn count(&mut self, item_size: usize) -> Result<usize, RbxError> {
        let count = self.u32()? as usize;
        if count.saturating_mul(item_size) > self.data.len() - self.offset {
            return Err(truncated());
        }
        return Ok(count);
    }

    fn binary_string(&mut self) -> Result<&'a [u8], RbxError> {
        let length = self.u32()? as usize;
        return self.bytes(length);
    }

    fn string(&mut self) -> Result<String, RbxError> {
        Ok(String::from_utf8_lossy(self.binary_string()?).into_owned())
    }

    /// `count` big-endian values of `N` bytes, stored byte plane by plane
    fn interleaved<const N: usize>(&mut self, count: usize) -> Result<Vec<[u8; N]>, RbxError> {
        let block = self.bytes(count.checked_mul(N).ok_or_else(truncated)?)?;
        return Ok((0..count)
            .map(|index| std::array::from_fn(|plane| block[plane * count + index]))
            .collect());
    }

    fn interleaved_u32(&mut self, count: usize) -> Result<Vec<u32>, RbxError> {
        Ok(self
            .interleaved::<4>(count)?
            .into_iter()
            .map(u32::from_be_bytes)
            .collect())
    }

    fn interleaved_i32(&mut self, count: usize) -> Result<Vec<i32>, RbxError> {
        Ok(self
            .interleaved_u32(count)?
            .into_iter()
            .map(|value| (value >> 1) as i32 ^ -((value & 1) as i32))
            .collect())
    }

    fn interleaved_f32(&mut self, count: usize) -> Result<Vec<f32>, RbxError> {
        Ok(self
            .interleaved_u32(count)?
            .into_iter()
            .map(|value| f32::from_bits(value.rotate_right(1)))
            .collect())
    }

    fn interleaved_u64(&mut self, count: usize) -> Result<Vec<u64>, RbxError> {
        Ok(self
            .interleaved::<8>(count)?
            .into_iter()
            .map(u64::from_be_bytes)
            .collect())
    }

    /// Referents: zigzag deltas from the one before
    fn referents(&mut self, count: usize) -> Result<Vec<Referent>, RbxError> {
        let mut current: Referent = 0;
        return Ok(self
            .interleaved_i32(count)?
            .into_iter()
            .map(|delta| {
                current = current.wrapping_add(delta);
                current
            })
            .collect());
    }
}

/// What a decoder knows about one class's instances
struct ClassInfo {
    class_name: Name,
    referents: Arc<[Referent]>,
    /// Each property read so far, by name, with its value for each instance
    columns: Vec<(Name, Vec<Variant>)>,
}

impl ClassInfo {
    /// Give each instance its properties, from the columns: in name order,
    /// sharing the names, and in one allocation each. Of two columns with
    /// one name, the later wins
    fn give_properties(self, document: &mut Document) {
        let mut columns = self.columns;
        columns.sort_by(|a, b| a.0.cmp(&b.0));
        let mut kept: Vec<(Name, std::vec::IntoIter<Variant>)> = Vec::with_capacity(columns.len());
        for (name, values) in columns {
            match kept.last_mut() {
                Some(last) if last.0 == name => *last = (name, values.into_iter()),
                _ => kept.push((name, values.into_iter())),
            }
        }

        for &referent in self.referents.iter() {
            let mut entries = Vec::with_capacity(kept.len());
            for (name, values) in &mut kept {
                if let Some(value) = values.next() {
                    entries.push((name.clone(), value));
                }
            }
            if let Some(instance) = document.get_mut(referent) {
                instance.properties = Properties::from_sorted(entries);
            }
        }
    }
}

/// Decode a binary model or place
pub fn decode(data: &[u8]) -> Result<Document, RbxError> {
    decode_within(data, Budget::for_file(data.len()))
}

/// Decode a binary model or place, taking no more memory than `budget`
pub(super) fn decode_within(data: &[u8], mut budget: Budget) -> Result<Document, RbxError> {
    if !data.starts_with(MAGIC) {
        return Err(RbxError::Malformed(
            "not a binary Roblox document".to_owned(),
        ));
    }
    if data.len() < HEADER_SIZE {
        return Err(truncated());
    }

    let mut document = Document::new();
    let mut classes: HashMap<u32, ClassInfo> = HashMap::new();
    let mut shared_strings: Vec<Arc<[u8]>> = Vec::new();
    let mut links: Vec<(Referent, Referent)> = Vec::new();

    let mut file = Reader::new(data);
    file.offset = HEADER_SIZE;
    while file.offset < data.len() {
        let name: [u8; 4] = file.array()?;
        let compressed_size = file.u32()? as usize;
        let uncompressed_size = file.u32()? as usize;
        file.bytes(4)?;
        if uncompressed_size > MAX_CHUNK_SIZE {
            return Err(RbxError::Malformed(format!(
                "chunk declares {uncompressed_size} bytes"
            )));
        }
        budget.charge(1, uncompressed_size)?;

        let chunk = if compressed_size == 0 {
            file.bytes(uncompressed_size)?.to_vec()
        } else {
            decompress_chunk(file.bytes(compressed_size)?, uncompressed_size)?
        };

        let mut reader = Reader::new(&chunk);
        match &name {
            b"META" => {
                let count = reader.count(8)?;
                budget.charge(count, METADATA_ENTRY_SIZE)?;
                let entries: Vec<(String, String)> = (0..count)
                    .map(|_| Ok((reader.string()?, reader.string()?)))
                    .collect::<Result<_, RbxError>>()?;
                document.extend_metadata(entries);
            }
            b"SSTR" => {
                reader.u32()?;
                let count = reader.count(20)?;
                budget.charge(count, SHARED_STRING_SIZE)?;
                for _ in 0..count {
                    reader.bytes(16)?;
                    shared_strings.push(reader.binary_string()?.into());
                }
            }
            b"INST" => read_instances(&mut reader, &mut document, &mut classes, &mut budget)?,
            b"PROP" => read_property(
                &mut reader,
                &mut document,
                &mut classes,
                &shared_strings,
                &mut budget,
            )?,
            b"PRNT" => {
                reader.u8()?;
                let count = reader.count(8)?;
                let children = reader.referents(count)?;
                let parents = reader.referents(count)?;
                links.extend(children.into_iter().zip(parents));
            }
            b"END\0" => break,
            _ => document.raw_chunks.push(RawChunk { name, data: chunk }),
        }
    }

    // Instances are counted one by one, as a list whose number a later one
    // took over is no longer among the classes
    let instances = document
        .instances()
        .map(|instance| (&instance.class_name, 1, Vec::new()));
    let columns = classes.values().map(|class| {
        let names = class.columns.iter().map(|(name, _)| name).collect();
        return (&class.class_name, 0, names);
    });
    budget.check_columns(instances.chain(columns))?;
    for class in classes.into_values() {
        class.give_properties(&mut document);
    }

    // A place's roots are its services, whose order means nothing. They stay
    // as they are, so a place is written as it was read
    document.set_parents(&links);
    if !document.is_place() {
        document.order_roots(links.iter().map(|&(child, _)| child));
    }
    return Ok(document);
}

/// A compressed chunk's data, in Zstandard or LZ4 as its start tells
fn decompress_chunk(stored: &[u8], uncompressed_size: usize) -> Result<Vec<u8>, RbxError> {
    if stored.starts_with(&zstd::MAGIC) {
        return Ok(zstd::decompress_frame(stored, uncompressed_size)?);
    }
    return Ok(lz4::decompress_block(stored, uncompressed_size)?);
}

/// Whether a binary document is a place: whether one of its INST chunks
/// declares services, or instances of a class only places hold. Reads the
/// chunks only as far as the last INST chunk, which come before every
/// property, and skips the others' data unread
pub(crate) fn is_place(reader: &mut dyn Read) -> Result<bool, RbxError> {
    let mut header = [0; HEADER_SIZE];
    reader.read_exact(&mut header).map_err(|_| truncated())?;
    if !header.starts_with(MAGIC) {
        return Ok(false);
    }
    loop {
        let mut chunk_header = [0; 16];
        reader
            .read_exact(&mut chunk_header)
            .map_err(|_| truncated())?;
        let mut fields = Reader::new(&chunk_header);
        let name: [u8; 4] = fields.array()?;
        let compressed_size = fields.u32()? as usize;
        let uncompressed_size = fields.u32()? as usize;
        let stored_size = if compressed_size == 0 {
            uncompressed_size
        } else {
            compressed_size
        };
        match &name {
            b"INST" => {}
            b"PROP" | b"PRNT" | b"END\0" => return Ok(false),
            _ => {
                let skipped = io::copy(&mut reader.take(stored_size as u64), &mut io::sink())
                    .map_err(|_| truncated())?;
                if skipped != stored_size as u64 {
                    return Err(truncated());
                }
                continue;
            }
        }
        if uncompressed_size > MAX_CHUNK_SIZE {
            return Err(RbxError::Malformed(format!(
                "chunk declares {uncompressed_size} bytes"
            )));
        }

        let mut stored = Vec::new();
        reader
            .take(stored_size as u64)
            .read_to_end(&mut stored)
            .map_err(|_| truncated())?;
        let chunk = if compressed_size == 0 {
            stored
        } else {
            decompress_chunk(&stored, uncompressed_size)?
        };
        let mut instances = Reader::new(&chunk);
        instances.u32()?;
        let class_name = instances.string()?;
        let has_services = instances.u8()? != 0;
        if has_services || super::PLACE_CLASSES.contains(&class_name.as_str()) {
            return Ok(true);
        }
    }
}

fn read_instances(
    reader: &mut Reader<'_>,
    document: &mut Document,
    classes: &mut HashMap<u32, ClassInfo>,
    budget: &mut Budget,
) -> Result<(), RbxError> {
    let type_index = reader.u32()?;
    let class_name = Name::from(reader.string()?);
    let is_service = reader.u8()? != 0;
    let count = reader.count(4)?;

    // Every instance has its class's name of its own once written as XML
    budget.charge(count, INSTANCE_SIZE + class_name.as_str().len())?;
    let referents = reader.referents(count)?;
    let service_flags = if is_service {
        reader.bytes(count)?.to_vec()
    } else {
        Vec::new()
    };

    for (index, &referent) in referents.iter().enumerate() {
        document.insert_with_referent(class_name.clone(), referent, None)?;
        if let Some(instance) = document.get_mut(referent) {
            instance.is_service = service_flags.get(index).is_some_and(|&flag| flag != 0);
        }
    }
    classes.insert(
        type_index,
        ClassInfo {
            class_name,
            referents: referents.into(),
            columns: Vec::new(),
        },
    );
    return Ok(());
}

/// Read one property of a class's instances, into the class's columns
fn read_property(
    reader: &mut Reader<'_>,
    document: &mut Document,
    classes: &mut HashMap<u32, ClassInfo>,
    shared_strings: &[Arc<[u8]>],
    budget: &mut Budget,
) -> Result<(), RbxError> {
    let type_index = reader.u32()?;
    let name = reader.string()?;
    let type_id = reader.u8()?;
    let Some(class) = classes.get_mut(&type_index) else {
        // A property of an undeclared class has nowhere to go
        return Ok(());
    };
    let count = class.referents.len();

    // Every type has at least a byte for each value. One this does not know
    // may have fewer, and keeps the class's name instead
    let values = count.min(reader.data.len() - reader.offset);
    budget.charge(values, VALUE_SIZE + name.len())?;
    budget.charge(1, class.class_name.as_str().len())?;

    let Some(mut values) = read_values(reader, type_id, count, shared_strings)? else {
        document.raw_properties.push(RawProperty {
            class_name: class.class_name.to_string(),
            name,
            type_id,
            payload: reader.data[reader.offset..].to_vec(),
            owners: RawOwners::Instances(class.referents.clone()),
        });
        return Ok(());
    };
    if super::BINARY_STRING_PROPERTIES.contains(&name.as_str()) {
        for value in &mut values {
            if let Variant::String(text) = value {
                *value = Variant::BinaryString(std::mem::take(text).into_bytes());
            }
        }
    }
    class.columns.push((Name::from(name), values));
    return Ok(());
}

fn read_vector3s(reader: &mut Reader<'_>, count: usize) -> Result<Vec<Vector3>, RbxError> {
    let xs = reader.interleaved_f32(count)?;
    let ys = reader.interleaved_f32(count)?;
    let zs = reader.interleaved_f32(count)?;
    return Ok((0..count)
        .map(|index| Vector3 {
            x: xs[index],
            y: ys[index],
            z: zs[index],
        })
        .collect());
}

fn read_cframes(
    reader: &mut Reader<'_>,
    count: usize,
    quaternion: bool,
) -> Result<Vec<CFrame>, RbxError> {
    let mut orientations = Vec::with_capacity(count);
    for _ in 0..count {
        let id = reader.u8()?;
        let orientation = if id != 0 {
            special_orientation(id).unwrap_or(CFrame::IDENTITY)
        } else if quaternion {
            quaternion_to_matrix([reader.f32()?, reader.f32()?, reader.f32()?, reader.f32()?])
        } else {
            let mut rows = [[0.0; 3]; 3];
            for value in rows.iter_mut().flatten() {
                *value = reader.f32()?;
            }
            rows
        };
        orientations.push(orientation);
    }
    let positions = read_vector3s(reader, count)?;
    return Ok(orientations
        .into_iter()
        .zip(positions)
        .map(|(orientation, position)| CFrame {
            position,
            orientation,
        })
        .collect());
}

/// The values of one property chunk, or `None` for a type this does not know
fn read_values(
    reader: &mut Reader<'_>,
    type_id: u8,
    count: usize,
    shared_strings: &[Arc<[u8]>],
) -> Result<Option<Vec<Variant>>, RbxError> {
    let values = match type_id {
        0x01 => (0..count)
            .map(|_| {
                let raw = reader.binary_string()?;
                Ok(match std::str::from_utf8(raw) {
                    Ok(text) => Variant::String(text.to_owned()),
                    Err(_) => Variant::BinaryString(raw.to_vec()),
                })
            })
            .collect::<Result<_, RbxError>>()?,
        0x02 => reader
            .bytes(count)?
            .iter()
            .map(|&byte| Variant::Bool(byte != 0))
            .collect(),
        0x03 => reader
            .interleaved_i32(count)?
            .into_iter()
            .map(Variant::Int32)
            .collect(),
        0x04 => reader
            .interleaved_f32(count)?
            .into_iter()
            .map(Variant::Float32)
            .collect(),
        0x05 => (0..count)
            .map(|_| reader.f64().map(Variant::Float64))
            .collect::<Result<_, _>>()?,
        0x06 => {
            let scales = reader.interleaved_f32(count)?;
            let offsets = reader.interleaved_i32(count)?;
            scales
                .into_iter()
                .zip(offsets)
                .map(|(scale, offset)| Variant::UDim(UDim { scale, offset }))
                .collect()
        }
        0x07 => {
            let x_scales = reader.interleaved_f32(count)?;
            let y_scales = reader.interleaved_f32(count)?;
            let x_offsets = reader.interleaved_i32(count)?;
            let y_offsets = reader.interleaved_i32(count)?;
            (0..count)
                .map(|index| {
                    Variant::UDim2(UDim2 {
                        x: UDim {
                            scale: x_scales[index],
                            offset: x_offsets[index],
                        },
                        y: UDim {
                            scale: y_scales[index],
                            offset: y_offsets[index],
                        },
                    })
                })
                .collect()
        }
        0x08 => (0..count)
            .map(|_| {
                let mut floats = [0.0; 6];
                for value in &mut floats {
                    *value = reader.f32()?;
                }
                Ok(Variant::Ray(Ray {
                    origin: Vector3 {
                        x: floats[0],
                        y: floats[1],
                        z: floats[2],
                    },
                    direction: Vector3 {
                        x: floats[3],
                        y: floats[4],
                        z: floats[5],
                    },
                }))
            })
            .collect::<Result<_, RbxError>>()?,
        0x09 => reader
            .bytes(count)?
            .iter()
            .map(|&bits| Variant::Faces(Faces { bits }))
            .collect(),
        0x0a => reader
            .bytes(count)?
            .iter()
            .map(|&bits| Variant::Axes(Axes { bits }))
            .collect(),
        0x0b => reader
            .interleaved_u32(count)?
            .into_iter()
            .map(|number| Variant::BrickColor(BrickColor { number }))
            .collect(),
        0x0c => read_vector3s(reader, count)?
            .into_iter()
            .map(|vector| {
                Variant::Color3(Color3 {
                    r: vector.x,
                    g: vector.y,
                    b: vector.z,
                })
            })
            .collect(),
        0x0d => {
            let xs = reader.interleaved_f32(count)?;
            let ys = reader.interleaved_f32(count)?;
            xs.into_iter()
                .zip(ys)
                .map(|(x, y)| Variant::Vector2(Vector2 { x, y }))
                .collect()
        }
        0x0e => read_vector3s(reader, count)?
            .into_iter()
            .map(Variant::Vector3)
            .collect(),
        0x0f => (0..count)
            .map(|_| {
                Ok(Variant::Vector2int16(Vector2int16 {
                    x: reader.i16()?,
                    y: reader.i16()?,
                }))
            })
            .collect::<Result<_, RbxError>>()?,
        0x10 | 0x11 => read_cframes(reader, count, type_id == 0x11)?
            .into_iter()
            .map(Variant::CFrame)
            .collect(),
        0x12 => reader
            .interleaved_u32(count)?
            .into_iter()
            .map(|value| Variant::Enum(EnumValue { value }))
            .collect(),
        0x13 => reader
            .referents(count)?
            .into_iter()
            .map(|referent| Variant::Ref((referent != -1).then_some(referent)))
            .collect(),
        0x14 => (0..count)
            .map(|_| {
                Ok(Variant::Vector3int16(Vector3int16 {
                    x: reader.i16()?,
                    y: reader.i16()?,
                    z: reader.i16()?,
                }))
            })
            .collect::<Result<_, RbxError>>()?,
        0x15 => (0..count)
            .map(|_| {
                let keys = reader.count(12)?;
                let keypoints = (0..keys)
                    .map(|_| {
                        Ok(NumberSequenceKeypoint {
                            time: reader.f32()?,
                            value: reader.f32()?,
                            envelope: reader.f32()?,
                        })
                    })
                    .collect::<Result<_, RbxError>>()?;
                Ok(Variant::NumberSequence(NumberSequence { keypoints }))
            })
            .collect::<Result<_, RbxError>>()?,
        0x16 => (0..count)
            .map(|_| {
                let keys = reader.count(20)?;
                let keypoints = (0..keys)
                    .map(|_| {
                        let time = reader.f32()?;
                        let color = Color3 {
                            r: reader.f32()?,
                            g: reader.f32()?,
                            b: reader.f32()?,
                        };
                        reader.f32()?;
                        Ok(ColorSequenceKeypoint { time, color })
                    })
                    .collect::<Result<_, RbxError>>()?;
                Ok(Variant::ColorSequence(ColorSequence { keypoints }))
            })
            .collect::<Result<_, RbxError>>()?,
        0x17 => (0..count)
            .map(|_| {
                Ok(Variant::NumberRange(NumberRange {
                    min: reader.f32()?,
                    max: reader.f32()?,
                }))
            })
            .collect::<Result<_, RbxError>>()?,
        0x18 => {
            let planes: Vec<Vec<f32>> = (0..4)
                .map(|_| reader.interleaved_f32(count))
                .collect::<Result<_, _>>()?;
            (0..count)
                .map(|index| {
                    Variant::Rect(Rect {
                        min: Vector2 {
                            x: planes[0][index],
                            y: planes[1][index],
                        },
                        max: Vector2 {
                            x: planes[2][index],
                            y: planes[3][index],
                        },
                    })
                })
                .collect()
        }
        0x19 => (0..count)
            .map(|_| {
                let flags = reader.u8()?;
                let acoustic = flags & 0x02 != 0;
                if flags & 0x01 == 0 {
                    return Ok(Variant::PhysicalProperties(PhysicalProperties::Default {
                        acoustic_absorption: acoustic,
                    }));
                }
                let mut custom = CustomPhysicalProperties {
                    density: reader.f32()?,
                    friction: reader.f32()?,
                    elasticity: reader.f32()?,
                    friction_weight: reader.f32()?,
                    elasticity_weight: reader.f32()?,
                    acoustic_absorption: None,
                };
                if acoustic {
                    custom.acoustic_absorption = Some(reader.f32()?);
                }
                Ok(Variant::PhysicalProperties(PhysicalProperties::Custom(
                    custom,
                )))
            })
            .collect::<Result<_, RbxError>>()?,
        0x1a => {
            let planes = reader.bytes(count.checked_mul(3).ok_or_else(truncated)?)?;
            (0..count)
                .map(|index| {
                    Variant::Color3uint8(Color3uint8 {
                        r: planes[index],
                        g: planes[count + index],
                        b: planes[2 * count + index],
                    })
                })
                .collect()
        }
        0x1b => reader
            .interleaved_u64(count)?
            .into_iter()
            .map(|value| Variant::Int64((value >> 1) as i64 ^ -((value & 1) as i64)))
            .collect(),
        0x1c => reader
            .interleaved_u32(count)?
            .into_iter()
            .map(|index| {
                Variant::SharedString(
                    shared_strings
                        .get(index as usize)
                        .cloned()
                        .unwrap_or_default(),
                )
            })
            .collect(),
        0x1d => (0..count)
            .map(|_| Ok(Variant::Bytecode(reader.binary_string()?.to_vec())))
            .collect::<Result<_, RbxError>>()?,
        0x1e => {
            reader.u8()?;
            let cframes = read_cframes(reader, count, false)?;
            reader.u8()?;
            let present = reader.bytes(count)?;
            cframes
                .into_iter()
                .zip(present)
                .map(|(cframe, &present)| Variant::OptionalCFrame((present != 0).then_some(cframe)))
                .collect()
        }
        0x1f => reader
            .interleaved::<16>(count)?
            .into_iter()
            .map(|record| {
                Variant::UniqueId(UniqueId {
                    index: u32::from_be_bytes([record[0], record[1], record[2], record[3]]),
                    time: u32::from_be_bytes([record[4], record[5], record[6], record[7]]),
                    random: u64::from_be_bytes(record[8..16].try_into().unwrap_or([0; 8])),
                })
            })
            .collect(),
        0x20 => (0..count)
            .map(|_| {
                let family = reader.string()?;
                let weight = reader.u16()?;
                let style = reader.u8()?;
                let cached_face_id = reader.string()?;
                Ok(Variant::Font(Font {
                    family,
                    weight,
                    style,
                    cached_face_id,
                }))
            })
            .collect::<Result<_, RbxError>>()?,
        0x21 => reader
            .interleaved_u64(count)?
            .into_iter()
            .map(|bits| Variant::SecurityCapabilities(SecurityCapabilities { bits }))
            .collect(),
        0x22 => read_contents(reader, count)?,
        _ => return Ok(None),
    };
    return Ok(Some(values));
}

fn read_contents(reader: &mut Reader<'_>, count: usize) -> Result<Vec<Variant>, RbxError> {
    let source_types = reader.interleaved_i32(count)?;
    let uri_count = reader.count(4)?;
    let uris: Vec<String> = (0..uri_count)
        .map(|_| reader.string())
        .collect::<Result<_, _>>()?;
    let object_count = reader.count(4)?;
    let objects = reader.referents(object_count)?;
    let external_count = reader.count(4)?;
    let externals = reader.referents(external_count)?;

    let (mut uris, mut objects, mut externals) =
        (uris.into_iter(), objects.into_iter(), externals.into_iter());
    return Ok(source_types
        .into_iter()
        .map(|source_type| {
            Variant::Content(match source_type {
                0 => Content::None,
                1 => Content::Uri(uris.next().unwrap_or_default()),
                2 => match objects.next() {
                    Some(referent) => Content::Object((referent != -1).then_some(referent)),
                    None => {
                        Content::ExternalObject(externals.next().filter(|&referent| referent != -1))
                    }
                },
                other => Content::Other(other.cast_unsigned()),
            })
        })
        .collect());
}

// Writing

/// A growing chunk payload
#[derive(Default)]
struct Writer {
    data: Vec<u8>,
}

impl Writer {
    fn u8(&mut self, value: u8) {
        self.data.push(value);
    }

    fn u16(&mut self, value: u16) {
        self.data.extend_from_slice(&value.to_le_bytes());
    }

    fn i16(&mut self, value: i16) {
        self.data.extend_from_slice(&value.to_le_bytes());
    }

    fn u32(&mut self, value: u32) {
        self.data.extend_from_slice(&value.to_le_bytes());
    }

    fn f32(&mut self, value: f32) {
        self.data.extend_from_slice(&value.to_le_bytes());
    }

    fn f64(&mut self, value: f64) {
        self.data.extend_from_slice(&value.to_le_bytes());
    }

    fn length(&mut self, length: usize) {
        self.u32(u32::try_from(length).unwrap_or(u32::MAX));
    }

    fn binary_string(&mut self, bytes: &[u8]) {
        self.length(bytes.len());
        self.data.extend_from_slice(bytes);
    }

    fn interleaved<const N: usize>(&mut self, values: impl ExactSizeIterator<Item = [u8; N]>) {
        let count = values.len();
        let start = self.data.len();
        self.data.resize(start + count * N, 0);
        for (index, bytes) in values.enumerate() {
            for (plane, byte) in bytes.into_iter().enumerate() {
                self.data[start + plane * count + index] = byte;
            }
        }
    }

    fn interleaved_u32(&mut self, values: impl ExactSizeIterator<Item = u32>) {
        self.interleaved(values.map(u32::to_be_bytes));
    }

    fn interleaved_i32(&mut self, values: impl ExactSizeIterator<Item = i32>) {
        self.interleaved_u32(values.map(|value| ((value << 1) ^ (value >> 31)) as u32));
    }

    fn interleaved_f32(&mut self, values: impl ExactSizeIterator<Item = f32>) {
        self.interleaved_u32(values.map(|value| value.to_bits().rotate_left(1)));
    }

    fn interleaved_u64(&mut self, values: impl ExactSizeIterator<Item = u64>) {
        self.interleaved(values.map(u64::to_be_bytes));
    }

    fn referents(&mut self, referents: &[Referent]) {
        let mut previous: Referent = 0;
        let deltas: Vec<i32> = referents
            .iter()
            .map(|&referent| {
                let delta = referent.wrapping_sub(previous);
                previous = referent;
                delta
            })
            .collect();
        self.interleaved_i32(deltas.into_iter());
    }

    fn cframes(&mut self, cframes: &[CFrame]) {
        for cframe in cframes {
            self.u8(0);
            for value in cframe.orientation.iter().flatten() {
                self.f32(*value);
            }
        }
        self.interleaved_f32(cframes.iter().map(|cframe| cframe.position.x));
        self.interleaved_f32(cframes.iter().map(|cframe| cframe.position.y));
        self.interleaved_f32(cframes.iter().map(|cframe| cframe.position.z));
    }
}

/// Frame a chunk, LZ4-compressed when that makes it smaller
fn chunk(output: &mut Vec<u8>, name: &[u8; 4], data: &[u8]) {
    output.extend_from_slice(name);
    let length = |size: usize| u32::try_from(size).unwrap_or(u32::MAX).to_le_bytes();
    let compressed = if data.is_empty() {
        Vec::new()
    } else {
        lz4::compress_block(data)
    };
    if !compressed.is_empty() && compressed.len() < data.len() {
        output.extend_from_slice(&length(compressed.len()));
        output.extend_from_slice(&length(data.len()));
        output.extend_from_slice(&[0; 4]);
        output.extend_from_slice(&compressed);
    } else {
        output.extend_from_slice(&[0; 4]);
        output.extend_from_slice(&length(data.len()));
        output.extend_from_slice(&[0; 4]);
        output.extend_from_slice(data);
    }
}

/// Whether a value can be stored in a property chunk of `format`
fn fits(value: &Variant, format: Format) -> bool {
    value.format().binary_id() == format.binary_id()
}

/// The instances a raw property's payload holds values for, in its order, or
/// `None` if it can't be written: if they are not all of its class's
/// `members`, or not in the order an earlier payload `chosen` needs
fn raw_owners(
    raw: &RawProperty,
    members: &[Referent],
    chosen: Option<&Vec<Referent>>,
) -> Option<Vec<Referent>> {
    let count = match &raw.owners {
        RawOwners::Instances(owners) => owners.len(),
        RawOwners::Places(places) => places.len(),
    };
    if count != members.len() {
        return None;
    }
    let owners: Vec<Referent> = match &raw.owners {
        RawOwners::Instances(owners) => owners.to_vec(),
        RawOwners::Places(places) => places
            .iter()
            .map(|&place| members.get(place).copied())
            .collect::<Option<_>>()?,
    };
    if let Some(chosen) = chosen {
        return (owners == *chosen).then_some(owners);
    }
    let of_class: HashSet<Referent> = members.iter().copied().collect();
    let owning: HashSet<Referent> = owners.iter().copied().collect();
    return (owning == of_class).then_some(owners);
}

/// Encode a document as a binary model or place
///
/// Instances are numbered 0 up in breadth-first order from the roots, and
/// Ref and Content values are renumbered to match; a reference to an
/// instance outside the document becomes empty. Properties of a class are
/// written in name order, with instances lacking one given its default.
/// Property payloads this does not decode are written as they were read, if
/// their class still has the same instances.
pub fn encode(document: &Document) -> Vec<u8> {
    // Breadth-first order from the roots, as referents 0 up
    let order = document.breadth_first();
    let renumber: HashMap<Referent, Referent> = order
        .iter()
        .enumerate()
        .map(|(new, &old)| (old, new as Referent))
        .collect();
    let remap = |referent: Option<Referent>| referent.and_then(|old| renumber.get(&old).copied());

    // Classes in order of first appearance
    let mut class_names: Vec<&str> = Vec::new();
    let mut class_members: HashMap<&str, Vec<Referent>> = HashMap::new();
    for &referent in &order {
        let instance = &document
            .get(referent)
            .expect("ordered instances exist")
            .class_name;
        class_members
            .entry(instance.as_str())
            .or_insert_with(|| {
                class_names.push(instance.as_str());
                Vec::new()
            })
            .push(referent);
    }

    // A payload this does not decode keeps its order, so its class's
    // instances are listed in that order instead
    let mut raw_properties: Vec<&RawProperty> = Vec::new();
    let mut raw_orders: HashMap<&str, Vec<Referent>> = HashMap::new();
    // Many payloads can share one list of owners, and the answer for a list
    // never changes, so each is only checked once
    let mut checked: HashMap<(&str, *const u8), bool> = HashMap::new();
    for raw in &document.raw_properties {
        let Some(members) = class_members.get(raw.class_name.as_str()) else {
            continue;
        };
        let list = match &raw.owners {
            RawOwners::Instances(owners) => owners.as_ptr().cast(),
            RawOwners::Places(places) => places.as_ptr().cast(),
        };
        let is_written = *checked.entry((&raw.class_name, list)).or_insert_with(|| {
            let chosen = raw_orders.get(raw.class_name.as_str());
            let owners = raw_owners(raw, members, chosen);
            let is_written = owners.is_some();
            raw_orders.extend(owners.map(|owners| (raw.class_name.as_str(), owners)));
            return is_written;
        });
        if is_written {
            raw_properties.push(raw);
        }
    }
    class_members.extend(raw_orders);

    // Shared strings, deduplicated in order of first use
    let mut shared = SharedStrings::default();
    for &referent in &order {
        for value in document
            .get(referent)
            .into_iter()
            .flat_map(|instance| instance.properties.values())
        {
            if let Variant::SharedString(bytes) = value {
                shared.add(bytes);
            }
        }
    }

    let mut output = Vec::new();
    output.extend_from_slice(MAGIC);
    output.extend_from_slice(&0_u16.to_le_bytes());
    output.extend_from_slice(&(class_names.len() as u32).to_le_bytes());
    output.extend_from_slice(&(order.len() as u32).to_le_bytes());
    output.extend_from_slice(&[0; 8]);

    if !document.metadata.is_empty() {
        let mut meta = Writer::default();
        meta.length(document.metadata.len());
        for (key, value) in &document.metadata {
            meta.binary_string(key.as_bytes());
            meta.binary_string(value.as_bytes());
        }
        chunk(&mut output, b"META", &meta.data);
    }

    // The instances and their properties, which go after the shared strings.
    // Writing them can add the empty one
    let mut body = Vec::new();
    for (type_index, class_name) in class_names.iter().enumerate() {
        let members = &class_members[class_name];
        let instances: Vec<_> = members
            .iter()
            .filter_map(|&referent| document.get(referent))
            .collect();
        let is_service = instances.iter().any(|instance| instance.is_service);
        let mut inst = Writer::default();
        inst.u32(type_index as u32);
        inst.binary_string(class_name.as_bytes());
        inst.u8(u8::from(is_service));
        inst.length(members.len());
        let new: Vec<Referent> = members.iter().map(|referent| renumber[referent]).collect();
        inst.referents(&new);
        if is_service {
            for instance in &instances {
                inst.u8(u8::from(instance.is_service));
            }
        }
        chunk(&mut body, b"INST", &inst.data);
    }

    for (type_index, class_name) in class_names.iter().enumerate() {
        let instances: Vec<_> = class_members[class_name]
            .iter()
            .filter_map(|&referent| document.get(referent))
            .collect();
        let mut names: Vec<&str> = instances
            .iter()
            .flat_map(|instance| instance.properties.keys().map(Name::as_str))
            .collect();
        names.sort_unstable();
        names.dedup();

        for name in names {
            let Some(format) = instances
                .iter()
                .find_map(|instance| instance.properties.get(name).map(Variant::format))
            else {
                continue;
            };
            let default = Variant::default_for(format);
            let values: Vec<&Variant> = instances
                .iter()
                .map(|instance| {
                    instance
                        .properties
                        .get(name)
                        .filter(|value| fits(value, format))
                        .unwrap_or(&default)
                })
                .collect();

            let mut prop = Writer::default();
            prop.u32(type_index as u32);
            prop.binary_string(name.as_bytes());
            prop.u8(format.binary_id());
            write_values(&mut prop, format, &values, &remap, &mut shared);
            chunk(&mut body, b"PROP", &prop.data);
        }
    }

    let type_indices: HashMap<&str, u32> = class_names.iter().copied().zip(0..).collect();
    for raw in raw_properties {
        let mut prop = Writer::default();
        prop.u32(type_indices[raw.class_name.as_str()]);
        prop.binary_string(raw.name.as_bytes());
        prop.u8(raw.type_id);
        prop.data.extend_from_slice(&raw.payload);
        chunk(&mut body, b"PROP", &prop.data);
    }

    if !shared.strings.is_empty() {
        let mut sstr = Writer::default();
        sstr.u32(0);
        sstr.length(shared.strings.len());
        for bytes in &shared.strings {
            sstr.data.extend_from_slice(&Md5::digest(bytes));
            sstr.binary_string(bytes);
        }
        chunk(&mut output, b"SSTR", &sstr.data);
    }
    output.append(&mut body);

    for raw in &document.raw_chunks {
        chunk(&mut output, &raw.name, &raw.data);
    }

    let mut prnt = Writer::default();
    prnt.u8(0);
    prnt.length(order.len());
    let children: Vec<Referent> = order.iter().map(|referent| renumber[referent]).collect();
    let parents: Vec<Referent> = order
        .iter()
        .map(|&referent| {
            remap(
                document
                    .get(referent)
                    .and_then(|instance| instance.parent()),
            )
            .unwrap_or(-1)
        })
        .collect();
    prnt.referents(&children);
    prnt.referents(&parents);
    chunk(&mut output, b"PRNT", &prnt.data);
    chunk(&mut output, b"END\0", b"</roblox>");
    return output;
}

fn write_values(
    writer: &mut Writer,
    format: Format,
    values: &[&Variant],
    remap: &impl Fn(Option<Referent>) -> Option<Referent>,
    shared: &mut SharedStrings<'_>,
) {
    macro_rules! each {
        ($pattern:pat => $value:expr) => {
            values.iter().map(|value| match value {
                $pattern => $value,
                _ => unreachable!("values were checked against the format"),
            })
        };
    }

    match format {
        Format::String | Format::BinaryString => {
            for value in values {
                match value {
                    Variant::String(text) => writer.binary_string(text.as_bytes()),
                    Variant::BinaryString(bytes) => writer.binary_string(bytes),
                    _ => writer.binary_string(&[]),
                }
            }
        }
        Format::Bool => {
            for value in each!(Variant::Bool(value) => *value) {
                writer.u8(u8::from(value));
            }
        }
        Format::Int32 => writer.interleaved_i32(each!(Variant::Int32(value) => *value)),
        Format::Float32 => writer.interleaved_f32(each!(Variant::Float32(value) => *value)),
        Format::Float64 => {
            for value in each!(Variant::Float64(value) => *value) {
                writer.f64(value);
            }
        }
        Format::UDim => {
            writer.interleaved_f32(each!(Variant::UDim(udim) => udim.scale));
            writer.interleaved_i32(each!(Variant::UDim(udim) => udim.offset));
        }
        Format::UDim2 => {
            writer.interleaved_f32(each!(Variant::UDim2(udim) => udim.x.scale));
            writer.interleaved_f32(each!(Variant::UDim2(udim) => udim.y.scale));
            writer.interleaved_i32(each!(Variant::UDim2(udim) => udim.x.offset));
            writer.interleaved_i32(each!(Variant::UDim2(udim) => udim.y.offset));
        }
        Format::Ray => {
            for Ray { origin, direction } in each!(Variant::Ray(ray) => *ray) {
                for value in [
                    origin.x,
                    origin.y,
                    origin.z,
                    direction.x,
                    direction.y,
                    direction.z,
                ] {
                    writer.f32(value);
                }
            }
        }
        Format::Faces => {
            for faces in each!(Variant::Faces(faces) => *faces) {
                writer.u8(faces.bits);
            }
        }
        Format::Axes => {
            for axes in each!(Variant::Axes(axes) => *axes) {
                writer.u8(axes.bits);
            }
        }
        Format::BrickColor => {
            writer.interleaved_u32(each!(Variant::BrickColor(color) => color.number));
        }
        Format::Color3 => {
            writer.interleaved_f32(each!(Variant::Color3(color) => color.r));
            writer.interleaved_f32(each!(Variant::Color3(color) => color.g));
            writer.interleaved_f32(each!(Variant::Color3(color) => color.b));
        }
        Format::Vector2 => {
            writer.interleaved_f32(each!(Variant::Vector2(vector) => vector.x));
            writer.interleaved_f32(each!(Variant::Vector2(vector) => vector.y));
        }
        Format::Vector3 => {
            writer.interleaved_f32(each!(Variant::Vector3(vector) => vector.x));
            writer.interleaved_f32(each!(Variant::Vector3(vector) => vector.y));
            writer.interleaved_f32(each!(Variant::Vector3(vector) => vector.z));
        }
        Format::Vector2int16 => {
            for Vector2int16 { x, y } in each!(Variant::Vector2int16(vector) => *vector) {
                writer.i16(x);
                writer.i16(y);
            }
        }
        Format::CFrame => {
            let cframes: Vec<CFrame> = each!(Variant::CFrame(cframe) => *cframe).collect();
            writer.cframes(&cframes);
        }
        Format::Enum => writer.interleaved_u32(each!(Variant::Enum(item) => item.value)),
        Format::Ref => {
            let referents: Vec<Referent> =
                each!(Variant::Ref(referent) => remap(*referent).unwrap_or(-1)).collect();
            writer.referents(&referents);
        }
        Format::Vector3int16 => {
            for Vector3int16 { x, y, z } in each!(Variant::Vector3int16(vector) => *vector) {
                writer.i16(x);
                writer.i16(y);
                writer.i16(z);
            }
        }
        Format::NumberSequence => {
            for keypoints in each!(Variant::NumberSequence(sequence) => &sequence.keypoints) {
                writer.length(keypoints.len());
                for keypoint in keypoints {
                    writer.f32(keypoint.time);
                    writer.f32(keypoint.value);
                    writer.f32(keypoint.envelope);
                }
            }
        }
        Format::ColorSequence => {
            for keypoints in each!(Variant::ColorSequence(sequence) => &sequence.keypoints) {
                writer.length(keypoints.len());
                for keypoint in keypoints {
                    writer.f32(keypoint.time);
                    writer.f32(keypoint.color.r);
                    writer.f32(keypoint.color.g);
                    writer.f32(keypoint.color.b);
                    writer.f32(0.0);
                }
            }
        }
        Format::NumberRange => {
            for NumberRange { min, max } in each!(Variant::NumberRange(range) => *range) {
                writer.f32(min);
                writer.f32(max);
            }
        }
        Format::Rect => {
            writer.interleaved_f32(each!(Variant::Rect(rect) => rect.min.x));
            writer.interleaved_f32(each!(Variant::Rect(rect) => rect.min.y));
            writer.interleaved_f32(each!(Variant::Rect(rect) => rect.max.x));
            writer.interleaved_f32(each!(Variant::Rect(rect) => rect.max.y));
        }
        Format::PhysicalProperties => {
            for properties in each!(Variant::PhysicalProperties(properties) => properties) {
                match properties {
                    PhysicalProperties::Default {
                        acoustic_absorption,
                    } => {
                        writer.u8(if *acoustic_absorption { 2 } else { 0 });
                    }
                    PhysicalProperties::Custom(custom) => {
                        writer.u8(if custom.acoustic_absorption.is_some() {
                            3
                        } else {
                            1
                        });
                        for value in [
                            custom.density,
                            custom.friction,
                            custom.elasticity,
                            custom.friction_weight,
                            custom.elasticity_weight,
                        ] {
                            writer.f32(value);
                        }
                        if let Some(absorption) = custom.acoustic_absorption {
                            writer.f32(absorption);
                        }
                    }
                }
            }
        }
        Format::Color3uint8 => {
            let channels: [fn(Color3uint8) -> u8; 3] =
                [|color| color.r, |color| color.g, |color| color.b];
            for channel in channels {
                for color in each!(Variant::Color3uint8(color) => *color) {
                    writer.u8(channel(color));
                }
            }
        }
        Format::Int64 => writer
            .interleaved_u64(each!(Variant::Int64(value) => ((value << 1) ^ (value >> 63)) as u64)),
        Format::SharedString => {
            writer.interleaved_u32(each!(Variant::SharedString(bytes) => shared.index(bytes)));
        }
        Format::Bytecode => {
            for bytes in each!(Variant::Bytecode(bytes) => bytes) {
                writer.binary_string(bytes);
            }
        }
        Format::OptionalCFrame => {
            let cframes: Vec<CFrame> =
                each!(Variant::OptionalCFrame(cframe) => cframe.unwrap_or_default()).collect();
            writer.u8(Format::CFrame.binary_id());
            writer.cframes(&cframes);
            writer.u8(Format::Bool.binary_id());
            for present in each!(Variant::OptionalCFrame(cframe) => cframe.is_some()) {
                writer.u8(u8::from(present));
            }
        }
        Format::UniqueId => writer.interleaved(each!(Variant::UniqueId(id) => {
            let mut record = [0; 16];
            record[..4].copy_from_slice(&id.index.to_be_bytes());
            record[4..8].copy_from_slice(&id.time.to_be_bytes());
            record[8..].copy_from_slice(&id.random.to_be_bytes());
            record
        })),
        Format::Font => {
            for font in each!(Variant::Font(font) => font) {
                writer.binary_string(font.family.as_bytes());
                writer.u16(font.weight);
                writer.u8(font.style);
                writer.binary_string(font.cached_face_id.as_bytes());
            }
        }
        Format::SecurityCapabilities => {
            writer.interleaved_u64(
                each!(Variant::SecurityCapabilities(capabilities) => capabilities.bits),
            );
        }
        Format::Content => write_contents(writer, values, remap),
    }
}

fn write_contents(
    writer: &mut Writer,
    values: &[&Variant],
    remap: &impl Fn(Option<Referent>) -> Option<Referent>,
) {
    let mut source_types = Vec::with_capacity(values.len());
    let mut uris: Vec<&str> = Vec::new();
    let mut objects: Vec<Referent> = Vec::new();
    let mut externals: Vec<Referent> = Vec::new();

    // A file lists the objects before the external ones but not which value
    // is which, so an external one before an object would swap with it. It
    // means nothing outside the program that made it, so it is left empty
    let last_object = values
        .iter()
        .rposition(|value| matches!(value, Variant::Content(Content::Object(_))));
    for (index, value) in values.iter().enumerate() {
        let Variant::Content(content) = value else {
            unreachable!("values were checked against the format");
        };
        source_types.push(match content {
            Content::None => 0,
            Content::Uri(uri) => {
                uris.push(uri);
                1
            }
            Content::Object(referent) => {
                objects.push(remap(*referent).unwrap_or(-1));
                2
            }
            Content::ExternalObject(_) if last_object.is_some_and(|last| index < last) => {
                objects.push(-1);
                2
            }
            Content::ExternalObject(referent) => {
                externals.push(referent.unwrap_or(-1));
                2
            }
            Content::Other(source_type) => source_type.cast_signed(),
        });
    }
    writer.interleaved_i32(source_types.into_iter());
    writer.length(uris.len());
    for uri in uris {
        writer.binary_string(uri.as_bytes());
    }
    writer.length(objects.len());
    writer.referents(&objects);
    writer.length(externals.len());
    writer.referents(&externals);
}

#[cfg(test)]
mod tests {
    use super::{Reader, Variant, Writer, read_values, write_contents};
    use crate::rbx::Content;

    /// Every axis-aligned orientation ID decodes to Roblox's rotation matrix
    #[test]
    fn special_orientations_decode_to_roblox_matrices() {
        let expected: [(u8, [i8; 9]); 24] = [
            (0x02, [1, 0, 0, 0, 1, 0, 0, 0, 1]),
            (0x03, [1, 0, 0, 0, 0, -1, 0, 1, 0]),
            (0x05, [1, 0, 0, 0, -1, 0, 0, 0, -1]),
            (0x06, [1, 0, 0, 0, 0, 1, 0, -1, 0]),
            (0x07, [0, 1, 0, 1, 0, 0, 0, 0, -1]),
            (0x09, [0, 0, 1, 1, 0, 0, 0, 1, 0]),
            (0x0a, [0, -1, 0, 1, 0, 0, 0, 0, 1]),
            (0x0c, [0, 0, -1, 1, 0, 0, 0, -1, 0]),
            (0x0d, [0, 1, 0, 0, 0, 1, 1, 0, 0]),
            (0x0e, [0, 0, -1, 0, 1, 0, 1, 0, 0]),
            (0x10, [0, -1, 0, 0, 0, -1, 1, 0, 0]),
            (0x11, [0, 0, 1, 0, -1, 0, 1, 0, 0]),
            (0x14, [-1, 0, 0, 0, 1, 0, 0, 0, -1]),
            (0x15, [-1, 0, 0, 0, 0, 1, 0, 1, 0]),
            (0x17, [-1, 0, 0, 0, -1, 0, 0, 0, 1]),
            (0x18, [-1, 0, 0, 0, 0, -1, 0, -1, 0]),
            (0x19, [0, 1, 0, -1, 0, 0, 0, 0, 1]),
            (0x1b, [0, 0, -1, -1, 0, 0, 0, 1, 0]),
            (0x1c, [0, -1, 0, -1, 0, 0, 0, 0, -1]),
            (0x1e, [0, 0, 1, -1, 0, 0, 0, -1, 0]),
            (0x1f, [0, 1, 0, 0, 0, -1, -1, 0, 0]),
            (0x20, [0, 0, 1, 0, 1, 0, -1, 0, 0]),
            (0x22, [0, -1, 0, 0, 0, 1, -1, 0, 0]),
            (0x23, [0, 0, -1, 0, -1, 0, -1, 0, 0]),
        ];
        for (id, matrix) in expected {
            // The ID, then a zero position as three interleaved floats
            let payload = [vec![id], vec![0; 12]].concat();
            let mut reader = Reader::new(&payload);
            let values = read_values(&mut reader, 0x10, 1, &[])
                .expect("read")
                .expect("known");
            let Some(Variant::CFrame(cframe)) = values.first() else {
                panic!("expected a CFrame for orientation {id:#x}");
            };
            let rows: Vec<f32> = cframe.orientation.iter().flatten().copied().collect();
            let expected: Vec<f32> = matrix.iter().map(|&value| f32::from(value)).collect();
            assert_eq!(rows, expected, "orientation {id:#x}");
            assert_eq!(reader.offset, 13);
        }
    }

    /// Roblox stores source types as zigzag integers, so a URI is 2 and an object 4
    #[test]
    fn content_source_types_are_zigzag() {
        let uri = "rbxassetid://105896636425950";
        let payload = [
            // Nothing, a URI, an object, an external object, and a type this does not know
            [[0; 5], [0; 5], [0; 5], [0, 2, 4, 4, 6]].concat(),
            vec![1, 0, 0, 0, 28, 0, 0, 0],
            uri.as_bytes().to_vec(),
            // Referent 3 in the document, then referent 7 outside it
            vec![1, 0, 0, 0, 0, 0, 0, 6],
            vec![1, 0, 0, 0, 0, 0, 0, 14],
        ]
        .concat();
        let expected = [
            Content::None,
            Content::Uri(uri.to_owned()),
            Content::Object(Some(3)),
            Content::ExternalObject(Some(7)),
            Content::Other(3),
        ]
        .map(Variant::Content);

        let mut reader = Reader::new(&payload);
        let values = read_values(&mut reader, 0x22, expected.len(), &[])
            .expect("read")
            .expect("known");
        assert_eq!(values, expected);
        assert_eq!(reader.offset, payload.len());

        let mut writer = Writer::default();
        let borrowed: Vec<&Variant> = values.iter().collect();
        write_contents(&mut writer, &borrowed, &|referent| referent);
        assert_eq!(writer.data, payload);
    }
}
