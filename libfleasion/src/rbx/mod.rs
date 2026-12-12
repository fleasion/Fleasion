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
//! Chunks and property types this does not know are kept raw, so a binary
//! document round-trips. With the `python` feature, this is also
//! `libfleasion.rbx`.

pub mod binary;
mod document;
#[cfg(feature = "python")]
pub(crate) mod python;
#[cfg(test)]
mod tests;
pub mod variant;
pub mod xml;

use std::fmt;

use crate::compression::{CompressionError, gzip};

pub use document::{Document, Instance, RawChunk, RawProperty, Referent};
pub use variant::{Format, Variant};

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

/// The largest gzip-wrapped document unwrapped
const MAX_DOCUMENT_SIZE: usize = 1 << 30;

/// What kind of Roblox document some data is
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DocumentKind {
    /// A binary model
    Rbxm,
    /// An XML model
    Rbxmx,
    /// A place, binary or XML: a document holding a DataModel
    Rbxl,
}

impl DocumentKind {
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
}

impl fmt::Display for RbxError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Malformed(detail) | Self::Invalid(detail) => f.write_str(detail),
            Self::Compression(error) => error.fmt(f),
        }
    }
}

impl std::error::Error for RbxError {}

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

/// Read a document in either format, unwrapping gzip first
pub fn decode(data: &[u8]) -> Result<Document, RbxError> {
    let data = gzip::decompress_if_gzip(data, MAX_DOCUMENT_SIZE)?;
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

/// Tell what kind of Roblox document some data is, unwrapping gzip first, or
/// `None` when it is none. An XML document must hold at least one instance
pub fn classify(data: &[u8]) -> Option<DocumentKind> {
    let data = gzip::decompress_if_gzip(data, MAX_DOCUMENT_SIZE).ok()?;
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
