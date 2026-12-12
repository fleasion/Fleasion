//! Roblox documents: binary (`.rbxm`, `.rbxl`) and XML (`.rbxmx`, `.rbxlx`)
//! models and places, read into and written from a typed [`Document`]
//!
//! ```
//! use libfleasion::rbx::{Document, Variant, binary, xml};
//!
//! let mut document = Document::new();
//! let part = document.insert("Part", None)?;
//! if let Some(instance) = document.get_mut(part) {
//!     instance.properties.insert("Name".to_owned(), Variant::String("Brick".to_owned()));
//! }
//! let file = binary::encode(&document);
//! let read = binary::decode(&file)?;
//! assert_eq!(xml::decode(&xml::encode(&read))?.len(), 1);
//! # Ok::<(), libfleasion::rbx::RbxError>(())
//! ```
//!
//! Documents are read from a [`Source`], data or a file, as Roblox delivers
//! them, after a CDN metadata header or Zstandard or gzip compression. Chunks and property types this does
//! not know are kept raw, so a binary document round-trips. With the
//! `python` feature, this is also `libfleasion.rbx`.

pub mod binary;
mod document;
#[cfg(feature = "python")]
pub(crate) mod python;
#[cfg(test)]
mod tests;
pub mod variant;
pub mod xml;

use std::fmt;

use crate::compression::CompressionError;
use crate::source::{FileError, Source};

pub use document::{Document, Instance, RawChunk, RawProperty, Referent};
pub use variant::{
    Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint, Content,
    CustomPhysicalProperties, EnumValue, Faces, Font, Format, NumberRange, NumberSequence,
    NumberSequenceKeypoint, PhysicalProperties, Ray, Rect, SecurityCapabilities, UDim, UDim2,
    UniqueId, Variant, Vector2, Vector2int16, Vector3, Vector3int16,
};

/// String properties Roblox types as binary strings, kept as bytes even when
/// their bytes are text
pub(crate) const BINARY_STRING_PROPERTIES: [&str; 7] = [
    "AttributesSerialize",
    "ChildData",
    "GuidBinaryString",
    "Markers",
    "MeshData",
    "Tags",
    "ValuesAndTimes",
];

/// The largest a compressed document may decompress to
const MAX_DOCUMENT_SIZE: usize = 1 << 30;

/// What kind of Roblox document some data is
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum DocumentKind {
    /// A binary model
    Rbxm,
    /// An XML model
    Rbxmx,
    /// A place, binary or XML: a document holding a DataModel
    Rbxl,
}

impl DocumentKind {
    /// Every kind
    pub const ALL: [Self; 3] = [Self::Rbxm, Self::Rbxmx, Self::Rbxl];

    /// The kind's usual file extension, without the dot
    pub const fn name(self) -> &'static str {
        match self {
            Self::Rbxm => "rbxm",
            Self::Rbxmx => "rbxmx",
            Self::Rbxl => "rbxl",
        }
    }
}

/// Why a document could not be read or changed. Raised in Python as
/// `libfleasion.rbx.RbxError`, a `ValueError`
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RbxError {
    /// The data is not a Roblox document, or is damaged
    Malformed(String),
    /// A request does not fit the document, such as an unknown referent
    Invalid(String),
    /// A chunk or wrapper failed to decompress
    Compression(CompressionError),
    /// The document's file could not be read
    File(FileError),
}

impl fmt::Display for RbxError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Malformed(detail) | Self::Invalid(detail) => f.write_str(detail),
            Self::Compression(error) => error.fmt(f),
            Self::File(error) => error.fmt(f),
        }
    }
}

impl std::error::Error for RbxError {}

impl From<FileError> for RbxError {
    fn from(error: FileError) -> Self {
        Self::File(error)
    }
}

impl From<CompressionError> for RbxError {
    fn from(error: CompressionError) -> Self {
        Self::Compression(error)
    }
}

/// Whether data, after any leading whitespace and byte order mark, looks
/// like XML
fn looks_like_xml(data: &[u8]) -> bool {
    let trimmed = data.trim_ascii_start();
    let trimmed = trimmed.strip_prefix(b"\xef\xbb\xbf").unwrap_or(trimmed);
    return trimmed.trim_ascii_start().starts_with(b"<");
}

/// The data from its first `<roblox` marker, which starts both formats,
/// or from the XML declaration before it, or the data itself if it has no
/// marker or already starts with markup. For document replacements saved
/// with some other header in front, which
/// [`crate::compression::strip_metadata`] does not know
pub fn strip_prefix(data: &[u8]) -> &[u8] {
    if looks_like_xml(data) {
        return data;
    }
    let Some(marker) = memchr::memmem::find(data, b"<roblox") else {
        return data;
    };
    let start = memchr::memmem::rfind(&data[..marker], b"<?xml").unwrap_or(marker);
    return &data[start..];
}

/// Read a document in either format, from data or a file
pub fn decode<'a>(source: impl Into<Source<'a>>) -> Result<Document, RbxError> {
    let data = source.into().read()?;
    let data = crate::compression::unwrap(&data, MAX_DOCUMENT_SIZE)?;
    if data.starts_with(binary::MAGIC) {
        return binary::decode(&data);
    }
    if looks_like_xml(&data) {
        return xml::decode(&data);
    }
    return Err(RbxError::Malformed("not a Roblox document".to_owned()));
}

/// Whether a binary document declares a DataModel, read from its INST
/// chunks alone
fn binary_declares_datamodel(data: &[u8]) -> Result<bool, RbxError> {
    let malformed = || RbxError::Malformed("binary data is truncated".to_owned());
    let mut offset = 32;
    while offset + 16 <= data.len() {
        let name = &data[offset..offset + 4];
        let size = |at: usize| -> Result<usize, RbxError> {
            let bytes = data.get(at..at + 4).ok_or_else(malformed)?;
            Ok(u32::from_le_bytes(bytes.try_into().map_err(|_| malformed())?) as usize)
        };
        let compressed = size(offset + 4)?;
        let uncompressed = size(offset + 8)?;
        offset += 16;
        if name == b"END\0" {
            break;
        }
        let stored_size = if compressed == 0 {
            uncompressed
        } else {
            compressed
        };
        let stored = data
            .get(offset..offset + stored_size)
            .ok_or_else(malformed)?;
        offset += stored_size;
        if name != b"INST" {
            continue;
        }

        let chunk = if compressed == 0 {
            stored.to_vec()
        } else if stored.starts_with(&crate::compression::zstd::MAGIC) {
            crate::compression::zstd::decompress_frame(stored, uncompressed)?
        } else {
            crate::compression::lz4::decompress_block(stored, uncompressed)?
        };
        let length = chunk.get(4..8).ok_or_else(malformed)?;
        let length = u32::from_le_bytes(length.try_into().map_err(|_| malformed())?) as usize;
        if chunk.get(8..8 + length) == Some(b"DataModel".as_slice()) {
            return Ok(true);
        }
    }
    return Ok(false);
}

/// Tell what kind of Roblox document some data or a file is, or `None` when
/// it is none or the file can't be read. An XML document must hold at least
/// one instance.
///
/// Telling a place from a model needs the whole document, and sometimes
/// decoding it. To ask only whether data is a binary or XML document, use
/// [`crate::asset::classify`], which reads just its start
pub fn classify<'a>(source: impl Into<Source<'a>>) -> Option<DocumentKind> {
    let data = source.into().read().ok()?;
    let data = crate::compression::unwrap(&data, MAX_DOCUMENT_SIZE).ok()?;
    if data.starts_with(binary::MAGIC) {
        let is_place = binary_declares_datamodel(&data).unwrap_or_else(|_| {
            binary::decode(&data).is_ok_and(|document| {
                document
                    .instances()
                    .any(|instance| instance.class_name == "DataModel")
            })
        });
        return Some(if is_place {
            DocumentKind::Rbxl
        } else {
            DocumentKind::Rbxm
        });
    }
    if !looks_like_xml(&data) {
        return None;
    }
    let is_place = xml::scan(&data)?;
    return Some(if is_place {
        DocumentKind::Rbxl
    } else {
        DocumentKind::Rbxmx
    });
}
