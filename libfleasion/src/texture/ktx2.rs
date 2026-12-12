//! Uncompressed `VK_FORMAT_R8G8B8A8_UNORM` KTX2 files, which Roblox accepts
//! for local TexturePack replacements, written with the same bytes as the
//! libktx-style files Fleasion's Python version wrote

use super::ktx::{
    KTX2_HEADER_SIZE, KTX2_LEVEL_ENTRY_SIZE, KTX2_MAGIC, Ktx2Header, Ktx2Level, ktx2_value,
};
use super::mips::{self, MipmapMode, full_level_count, level_size};
use super::{RgbaImage, TextureError, rgba_size};
use crate::source::Source;

#[cfg(feature = "python")]
use pyo3::prelude::*;

/// The Vulkan format of uncompressed 8-bit RGBA
pub const VK_FORMAT_R8G8B8A8_UNORM: u32 = 37;

/// An image's mip levels, level 0 first, each of tightly packed RGBA8
/// pixels, as an uncompressed RGBA8 KTX2 file holds them
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.texture", frozen, eq)
)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MipChain {
    width: u32,
    height: u32,
    levels: Vec<Vec<u8>>,
}

/// Names the way [`RgbaImage::to_ktx2`] filters and lays out a file. It
/// changes whenever the bytes written for the same image would, so caches
/// of converted files can be keyed on it
pub const RGBA8_MIPS_VERSION: &[u8] = b"rgba8-mips-v3-normal-base-renorm";

/// The KTXwriter entry, naming the libktx version Roblox's own files carry
const KTX_WRITER: &[u8] = b"KTXwriter\0Unidentified app / libktx v4.4.2-10-gac2edf19\0";

fn padding(offset: usize, alignment: usize) -> usize {
    return offset.wrapping_neg() % alignment;
}

/// The data format descriptor for straight-alpha, linear, BT.709 RGBA8
fn rgba8_dfd() -> Vec<u8> {
    let mut samples = Vec::new();
    for (bit_offset, channel) in [(0_u16, 0_u8), (8, 1), (16, 2), (24, 15)] {
        samples.extend_from_slice(&bit_offset.to_le_bytes());
        // Bit length minus one, then the channel
        samples.extend_from_slice(&[7, channel, 0, 0, 0, 0]);
        samples.extend_from_slice(&0_u32.to_le_bytes());
        samples.extend_from_slice(&255_u32.to_le_bytes());
    }
    let block_size = 24 + samples.len();

    let mut dfd = Vec::new();
    dfd.extend_from_slice(&(4 + block_size as u32).to_le_bytes());
    // Vendor and descriptor type, then version 2 and the block size
    dfd.extend_from_slice(&0_u32.to_le_bytes());
    dfd.extend_from_slice(&2_u16.to_le_bytes());
    dfd.extend_from_slice(&(block_size as u16).to_le_bytes());
    // RGBSDA model, BT.709 primaries, linear transfer, straight alpha
    dfd.extend_from_slice(&[1, 1, 1, 0]);
    // Texel block dimensions minus one, then bytes per plane
    dfd.extend_from_slice(&[0, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0]);
    dfd.extend_from_slice(&samples);
    return dfd;
}

/// The key/value data: one KTXwriter entry, padded to 4 bytes
fn kvd() -> Vec<u8> {
    let mut entry = (KTX_WRITER.len() as u32).to_le_bytes().to_vec();
    entry.extend_from_slice(KTX_WRITER);
    entry.resize(entry.len() + padding(entry.len(), 4), 0);
    return entry;
}

impl MipChain {
    /// A chain from its levels, level 0 first
    ///
    /// Each level must be the exact RGBA8 size of its mip, there must be at
    /// least one, and there may be no more than a full chain has.
    pub fn new(width: u32, height: u32, levels: Vec<Vec<u8>>) -> Result<Self, TextureError> {
        if width == 0 || height == 0 {
            return Err(TextureError::Invalid(format!(
                "invalid KTX2 dimensions {width}x{height}"
            )));
        }
        if levels.is_empty() {
            return Err(TextureError::Invalid(
                "KTX2 requires at least one mip level".to_owned(),
            ));
        }
        let max_levels = full_level_count(width, height);
        if levels.len() > max_levels {
            return Err(TextureError::Invalid(format!(
                "too many KTX2 mip levels: {} > {max_levels} for {width}x{height}",
                levels.len()
            )));
        }
        for (index, level) in levels.iter().enumerate() {
            let (level_width, level_height) = level_size(width, height, index);
            let expected = rgba_size(level_width, level_height)?;
            if level.len() != expected {
                return Err(TextureError::Invalid(format!(
                    "RGBA mip {index} size mismatch: {} != {expected} ({level_width}x{level_height})",
                    level.len()
                )));
            }
        }
        return Ok(Self {
            width,
            height,
            levels,
        });
    }

    /// The full chain of an image, filtered with `mode`
    pub fn of_image(image: &RgbaImage, mode: MipmapMode) -> Self {
        return Self {
            width: image.width(),
            height: image.height(),
            levels: mips::rgba8_chain(image, mode),
        };
    }

    /// The width of level 0
    pub const fn width(&self) -> u32 {
        self.width
    }

    /// The height of level 0
    pub const fn height(&self) -> u32 {
        self.height
    }

    /// The levels, level 0 first
    pub fn levels(&self) -> &[Vec<u8>] {
        &self.levels
    }

    pub fn into_levels(self) -> Vec<Vec<u8>> {
        self.levels
    }

    /// Level 0 as an image
    pub fn base(&self) -> RgbaImage {
        return RgbaImage {
            width: self.width,
            height: self.height,
            pixels: self.levels[0].clone(),
        };
    }

    /// An uncompressed RGBA8 KTX2 file holding these levels unchanged
    pub fn to_ktx2(&self) -> Vec<u8> {
        let dfd = rgba8_dfd();
        let kvd = kvd();
        let dfd_offset = KTX2_HEADER_SIZE + KTX2_LEVEL_ENTRY_SIZE * self.levels.len();
        let kvd_offset = dfd_offset + dfd.len();
        let data_start = kvd_offset + kvd.len();

        // Payloads go smallest level first; the index stays level 0 first
        let mut cursor = data_start + padding(data_start, 4);
        let mut offsets = vec![0; self.levels.len()];
        let mut payload = vec![0; cursor - data_start];
        for index in (0..self.levels.len()).rev() {
            let gap = padding(cursor, 4);
            payload.resize(payload.len() + gap, 0);
            cursor += gap;
            offsets[index] = cursor;
            payload.extend_from_slice(&self.levels[index]);
            cursor += self.levels[index].len();
        }

        let mut file = Vec::with_capacity(cursor);
        file.extend_from_slice(&KTX2_MAGIC);
        for field in [
            VK_FORMAT_R8G8B8A8_UNORM,
            1, // typeSize
            self.width,
            self.height,
            0, // pixelDepth
            0, // layerCount: not an array texture
            1, // faceCount
            self.levels.len() as u32,
            0, // supercompressionScheme: none
            dfd_offset as u32,
            dfd.len() as u32,
            kvd_offset as u32,
            kvd.len() as u32,
        ] {
            file.extend_from_slice(&field.to_le_bytes());
        }
        // No supercompression global data
        file.extend_from_slice(&[0; 16]);
        for (offset, level) in offsets.iter().zip(&self.levels) {
            let length = level.len() as u64;
            file.extend_from_slice(&(*offset as u64).to_le_bytes());
            file.extend_from_slice(&length.to_le_bytes());
            file.extend_from_slice(&length.to_le_bytes());
        }
        file.extend_from_slice(&dfd);
        file.extend_from_slice(&kvd);
        file.extend_from_slice(&payload);
        return file;
    }
}

/// What a KTX2 file's header says about it, and Roblox's `packIndex` entry
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[cfg_attr(
    feature = "python",
    pyo3::pyclass(module = "libfleasion.texture", frozen, eq, get_all)
)]
pub struct Ktx2Info {
    /// The width of level 0, in pixels
    pub width: u32,
    /// The height of level 0, in pixels
    pub height: u32,
    /// The number of mip levels; 0 asks a reader to generate them
    pub level_count: u32,
    /// The Vulkan format of the pixels, or 0 for Basis
    pub vk_format: u32,
    /// The supercompression scheme: 0 for none, 1 for BasisLZ, 2 for
    /// Zstandard
    pub supercompression: u32,
    /// The pack of mip levels a Roblox TexturePack slot response holds,
    /// from its `packIndex` key, if it has one
    pub pack_index: Option<u32>,
}

impl Ktx2Info {
    /// Read the header of a KTX2 file, as Roblox delivers it, from data or a
    /// file. Fails if it is not KTX2
    pub fn read<'a>(source: impl Into<Source<'a>>) -> Result<Self, TextureError> {
        let data = source.into().read()?;
        let data = crate::compression::unwrap(&data, super::MAX_WRAPPED_SIZE)?;
        return Self::parse(&data).ok_or(TextureError::NotKtx);
    }

    /// The header of KTX2 data, or `None` if it is not KTX2. Only the first
    /// 80 bytes are needed, and the key/value data for the pack index
    pub fn parse(data: &[u8]) -> Option<Self> {
        if !data.starts_with(&KTX2_MAGIC) {
            return None;
        }
        let header = Ktx2Header::read(data)?;
        let pack_index = ktx2_value(data, b"packIndex")
            .and_then(|value| std::str::from_utf8(value).ok())
            .and_then(|value| value.trim().parse().ok());
        return Some(Self {
            width: header.width,
            height: header.height,
            level_count: header.level_count,
            vk_format: header.vk_format,
            supercompression: header.supercompression,
            pack_index,
        });
    }
}

impl MipChain {
    /// The levels of an uncompressed RGBA8 KTX2 file, or `None` for any
    /// other kind of file. Fails only if the source is a file that can't be
    /// read
    ///
    /// A level count of zero is read as one level, as older files had it.
    pub fn read<'a>(source: impl Into<Source<'a>>) -> Result<Option<Self>, TextureError> {
        let data = source.into().read()?;
        let Ok(unwrapped) = crate::compression::unwrap(&data, super::MAX_WRAPPED_SIZE) else {
            return Ok(None);
        };
        return Ok(parse(&unwrapped));
    }
}

/// The levels of uncompressed RGBA8 KTX2 data, as [`MipChain::read`] reads
/// them, without unwrapping it first
pub(super) fn parse(data: &[u8]) -> Option<MipChain> {
    if data.len() < KTX2_HEADER_SIZE + KTX2_LEVEL_ENTRY_SIZE || data[..12] != KTX2_MAGIC {
        return None;
    }
    let header = Ktx2Header::read(data)?;
    let level_count = header.level_count.max(1) as usize;
    let index_end = KTX2_HEADER_SIZE + KTX2_LEVEL_ENTRY_SIZE * level_count;
    let invalid = header.vk_format != VK_FORMAT_R8G8B8A8_UNORM
        || header.type_size != 1
        || header.width == 0
        || header.height == 0
        || header.depth != 0
        || header.layer_count != 0
        || header.face_count != 1
        || header.supercompression != 0
        || level_count > full_level_count(header.width, header.height)
        || index_end > data.len();
    if invalid {
        return None;
    }

    let mut levels = Vec::with_capacity(level_count);
    for index in 0..level_count {
        let level = Ktx2Level::read(data, index)?;
        let (level_width, level_height) = level_size(header.width, header.height, index);
        let expected = u64::from(level_width) * u64::from(level_height) * 4;
        let end = level.offset.checked_add(level.byte_length)?;
        if level.byte_length != expected
            || level.uncompressed_length != expected
            || level.offset < index_end as u64
            || end > data.len() as u64
        {
            return None;
        }
        levels.push(data[level.offset as usize..end as usize].to_vec());
    }
    return Some(MipChain {
        width: header.width,
        height: header.height,
        levels,
    });
}
