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
mod budget;
mod document;
mod name;
pub mod properties;
#[cfg(feature = "python")]
pub(crate) mod python;
mod shared_strings;
#[cfg(test)]
mod tests;
mod text;
pub mod variant;
pub mod xml;

use std::fmt;
use std::io::BufRead;

use crate::asset::AssetKind;
use crate::compression::CompressionError;
use crate::source::{FileError, Source};

use budget::Budget;

pub use document::{Document, Instance, RawChunk, RawOwners, RawProperty, Referent};
pub use name::Name;
pub(crate) use name::Names;
pub use properties::Properties;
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
/// valid document marker or is already recognized. For replacements saved
/// with some other header in front, which
/// [`crate::compression::strip_metadata`] does not know
pub fn strip_prefix(data: &[u8]) -> &[u8] {
    if crate::asset::sniff_prefix(data) != AssetKind::Unknown {
        return data;
    }
    let Some(marker) = memchr::memmem::find(data, b"<roblox") else {
        return data;
    };
    let candidate = &data[marker..];
    if candidate.starts_with(binary::MAGIC) {
        return candidate;
    }
    if let Some(start) = memchr::memmem::rfind(&data[..marker], b"<?xml ")
        && xml::has_roblox_root(&data[start..], false)
    {
        return &data[start..];
    }
    return if xml::has_roblox_root(candidate, false) {
        candidate
    } else {
        data
    };
}

/// Read a document in either format, from data or a file
pub fn decode<'a>(source: impl Into<Source<'a>>) -> Result<Document, RbxError> {
    let data = source.into().read()?;
    let budget = Budget::for_file(data.len());
    let data = crate::compression::unwrap(&data, MAX_DOCUMENT_SIZE)?;
    if data.starts_with(binary::MAGIC) {
        return binary::decode_within(&data, budget);
    }
    if looks_like_xml(&data) {
        return xml::decode_within(&data, budget);
    }
    return Err(RbxError::Malformed("not a Roblox document".to_owned()));
}

/// The classes whose instances only a place holds: the DataModel, and the
/// services every place has. Binary files mark services, but XML has no such
/// mark, and its roots may come in any order, so any of these tells
pub(crate) const PLACE_CLASSES: [&str; 13] = [
    "DataModel",
    "Workspace",
    "Lighting",
    "Players",
    "ReplicatedFirst",
    "ReplicatedStorage",
    "ServerScriptService",
    "ServerStorage",
    "SoundService",
    "StarterGui",
    "StarterPack",
    "StarterPlayer",
    "Teams",
];

/// Whether a document's payload, already unwrapped, is a place rather than
/// a model: whether it holds a service or a DataModel. Reads
/// only as far as it must: a binary document's chunks up to its last
/// instance list, skipping the rest, or an XML document's elements until an
/// instance tells. Data that is no document, or damaged, is not a place
pub(crate) fn is_place(payload: &mut dyn BufRead) -> bool {
    let Ok(head) = payload.fill_buf() else {
        return false;
    };
    if head.starts_with(binary::MAGIC) {
        return binary::is_place(payload).unwrap_or(false);
    }
    return xml::is_place(payload);
}

/// A document written as `to`, one of the four document kinds, read from
/// data or a file as Roblox delivers it. A payload already in that encoding
/// is returned as it is, unwrapped but not rewritten.
///
/// A model can't be written as a place, nor a place as a model: the kind
/// only chooses the encoding, binary or XML
pub fn convert<'a>(source: impl Into<Source<'a>>, to: AssetKind) -> Result<Vec<u8>, RbxError> {
    if !to.is_document() {
        return Err(RbxError::Invalid(format!(
            "{} is not a Roblox document kind",
            to.name()
        )));
    }
    let data = source.into().read()?;
    let payload = crate::compression::unwrap(&data, MAX_DOCUMENT_SIZE)?;
    let binary = payload.starts_with(binary::MAGIC);
    if !binary && !xml::has_roblox_root(&payload, true) {
        return Err(RbxError::Malformed("not a Roblox document".to_owned()));
    }
    if to.is_place() != is_place(&mut &payload[..]) {
        let detail = if to.is_place() {
            "a model can't be written as a place"
        } else {
            "a place can't be written as a model"
        };
        return Err(RbxError::Invalid(detail.to_owned()));
    }

    let to_binary = matches!(to, AssetKind::Rbxm | AssetKind::Rbxl);
    if to_binary == binary {
        return Ok(payload.into_owned());
    }
    let budget = Budget::for_file(data.len());
    let document = if binary {
        binary::decode_within(&payload, budget)?
    } else {
        xml::decode_within(&payload, budget)?
    };
    return Ok(if to_binary {
        binary::encode(&document)
    } else {
        xml::encode(&document)
    });
}
