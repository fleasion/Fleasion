//! What kind of asset some data is, from the magic numbers and structure at
//! its start, as Roblox delivers it or as it is
//!
//! ```
//! use libfleasion::asset::{self, AssetKind};
//!
//! assert_eq!(asset::classify(b"version 4.00\n"), AssetKind::Mesh);
//! assert_eq!(asset::sniff(b"\x1f\x8b\x08\0"), AssetKind::Gzip);
//! ```
//!
//! [`classify`] reads a payload prefix after any CDN metadata header and
//! Zstandard or gzip wrapper. Long headers are scanned in bounded windows.
//! Telling a place from a model reads on, through the chunks of a binary
//! document up to its instance lists, or through the elements of an XML
//! one until an instance tells. [`sniff`] looks at the bytes as they are. Neither ever fails: what can't be read or recognized is
//! [`AssetKind::Unknown`]. With the `python` feature, this is also
//! `libfleasion.asset`.

#[cfg(feature = "python")]
pub(crate) mod python;
#[cfg(test)]
mod tests;

use std::io::Read;

use quick_xml::Reader;
use quick_xml::events::Event;

use crate::compression::{gzip, zstd};
use crate::source::Source;
use crate::texture::ktx::{KTX1_MAGIC, KTX2_MAGIC};

/// The initial read for [`classify`], with room for a metadata header and
/// the compressed start of the payload
const RAW_PREFIX_SIZE: usize = 256 * 1024;

/// How much of a payload is enough to tell its kind
pub(crate) const PAYLOAD_PREFIX_SIZE: usize = 64 * 1024;

/// The kinds of asset Fleasion meets, as their bytes show them
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum AssetKind {
    /// A PNG image
    Png,
    /// A JPEG image
    Jpeg,
    /// A GIF image
    Gif,
    /// A WebP image
    Webp,
    /// A KTX texture
    Ktx1,
    /// A KTX2 texture
    Ktx2,
    /// A Roblox FileMesh
    Mesh,
    /// A binary Roblox model
    Rbxm,
    /// An XML Roblox model
    Rbxmx,
    /// A binary Roblox place
    Rbxl,
    /// An XML Roblox place
    Rbxlx,
    /// A TexturePack, naming a material's maps
    TexturePack,
    /// A Wavefront OBJ model
    Obj,
    /// Ogg audio, usually Vorbis
    Ogg,
    /// MP3 audio
    Mp3,
    /// FLAC audio
    Flac,
    /// WAV audio
    Wav,
    /// A TrueType font
    Ttf,
    /// An OpenType font with CFF outlines
    Otf,
    /// A TrueType font collection
    Ttc,
    /// A JSON document
    Json,
    /// gzip-compressed data, only from [`sniff`]
    Gzip,
    /// Zstandard-compressed data, only from [`sniff`]
    Zstd,
    /// Anything else
    Unknown,
}

impl AssetKind {
    /// Every kind, the unknown one last
    pub const ALL: [Self; 24] = [
        Self::Png,
        Self::Jpeg,
        Self::Gif,
        Self::Webp,
        Self::Ktx1,
        Self::Ktx2,
        Self::Mesh,
        Self::Rbxm,
        Self::Rbxmx,
        Self::Rbxl,
        Self::Rbxlx,
        Self::TexturePack,
        Self::Obj,
        Self::Ogg,
        Self::Mp3,
        Self::Flac,
        Self::Wav,
        Self::Ttf,
        Self::Otf,
        Self::Ttc,
        Self::Json,
        Self::Gzip,
        Self::Zstd,
        Self::Unknown,
    ];

    /// The kind's name, in lowercase
    pub const fn name(self) -> &'static str {
        match self {
            Self::Png => "png",
            Self::Jpeg => "jpeg",
            Self::Gif => "gif",
            Self::Webp => "webp",
            Self::Ktx1 => "ktx1",
            Self::Ktx2 => "ktx2",
            Self::Mesh => "mesh",
            Self::Rbxm => "rbxm",
            Self::Rbxmx => "rbxmx",
            Self::Rbxl => "rbxl",
            Self::Rbxlx => "rbxlx",
            Self::TexturePack => "texture_pack",
            Self::Obj => "obj",
            Self::Ogg => "ogg",
            Self::Mp3 => "mp3",
            Self::Flac => "flac",
            Self::Wav => "wav",
            Self::Ttf => "ttf",
            Self::Otf => "otf",
            Self::Ttc => "ttc",
            Self::Json => "json",
            Self::Gzip => "gzip",
            Self::Zstd => "zstd",
            Self::Unknown => "unknown",
        }
    }

    /// The usual file extension for the kind, with its dot, such as `.png`,
    /// or `.bin` for an unknown kind
    pub const fn extension(self) -> &'static str {
        match self {
            Self::Png => ".png",
            Self::Jpeg => ".jpg",
            Self::Gif => ".gif",
            Self::Webp => ".webp",
            Self::Ktx1 => ".ktx",
            Self::Ktx2 => ".ktx2",
            Self::Mesh => ".mesh",
            Self::Rbxm => ".rbxm",
            Self::Rbxmx => ".rbxmx",
            Self::Rbxl => ".rbxl",
            Self::Rbxlx => ".rbxlx",
            Self::TexturePack => ".xml",
            Self::Obj => ".obj",
            Self::Ogg => ".ogg",
            Self::Mp3 => ".mp3",
            Self::Flac => ".flac",
            Self::Wav => ".wav",
            Self::Ttf => ".ttf",
            Self::Otf => ".otf",
            Self::Ttc => ".ttc",
            Self::Json => ".json",
            Self::Gzip => ".gz",
            Self::Zstd => ".zst",
            Self::Unknown => ".bin",
        }
    }

    /// Whether the kind is an image: a picture format or a KTX texture
    pub const fn is_image(self) -> bool {
        matches!(
            self,
            Self::Png | Self::Jpeg | Self::Gif | Self::Webp | Self::Ktx1 | Self::Ktx2
        )
    }

    /// Whether the kind is a KTX or KTX2 texture
    pub const fn is_texture(self) -> bool {
        matches!(self, Self::Ktx1 | Self::Ktx2)
    }

    /// Whether the kind is audio
    pub const fn is_audio(self) -> bool {
        matches!(self, Self::Ogg | Self::Mp3 | Self::Flac | Self::Wav)
    }

    /// Whether the kind is a font
    pub const fn is_font(self) -> bool {
        matches!(self, Self::Ttf | Self::Otf | Self::Ttc)
    }

    /// Whether the kind is a Roblox document: a model or place, binary or
    /// XML
    pub const fn is_document(self) -> bool {
        matches!(self, Self::Rbxm | Self::Rbxmx | Self::Rbxl | Self::Rbxlx)
    }

    /// Whether the kind is a Roblox place, binary or XML
    pub const fn is_place(self) -> bool {
        matches!(self, Self::Rbxl | Self::Rbxlx)
    }

    /// The place kind in the same encoding, for a model kind, or the kind
    /// itself
    const fn as_place(self) -> Self {
        match self {
            Self::Rbxm => Self::Rbxl,
            Self::Rbxmx => Self::Rbxlx,
            other => other,
        }
    }
}

/// The kind of an asset's payload, as Roblox delivers it: the start of the
/// data, or of a file, after any CDN metadata header and Zstandard or gzip
/// wrapper. A file that can't be read is [`AssetKind::Unknown`]. A Roblox
/// document is read further, to tell a place from a model
pub fn classify<'a>(source: impl Into<Source<'a>>) -> AssetKind {
    let source = source.into();
    let Ok(raw) = source.read_prefix(RAW_PREFIX_SIZE) else {
        return AssetKind::Unknown;
    };
    // A metadata header can extend beyond the initial sniff window
    if raw.len() == RAW_PREFIX_SIZE && raw.starts_with(crate::compression::METADATA_MAGIC) {
        let Ok(mut reader) = crate::compression::payload_reader(source) else {
            return AssetKind::Unknown;
        };
        let mut head = Vec::new();
        if reader
            .by_ref()
            .take(PAYLOAD_PREFIX_SIZE as u64)
            .read_to_end(&mut head)
            .is_err()
        {
            return AssetKind::Unknown;
        }
        let kind = kind_of(&head, head.len() < PAYLOAD_PREFIX_SIZE);
        if kind.is_document()
            && crate::rbx::is_place(&mut std::io::BufReader::new(head.as_slice().chain(reader)))
        {
            return kind.as_place();
        }
        return kind;
    }
    let payload = crate::compression::unwrap_prefix(&raw, PAYLOAD_PREFIX_SIZE);

    // A payload cut short by the prefix may end mid-document
    let complete = payload.len() < PAYLOAD_PREFIX_SIZE && raw.len() < RAW_PREFIX_SIZE;
    let kind = kind_of(&payload, complete);
    if !kind.is_document() {
        return kind;
    }

    // Telling a place needs more than the start, unless the start is all
    let is_place = if complete {
        crate::rbx::is_place(&mut &payload[..])
    } else {
        crate::compression::payload_reader(source)
            .is_ok_and(|mut reader| crate::rbx::is_place(&mut *reader))
    };
    return if is_place { kind.as_place() } else { kind };
}

/// The kind of some data as it is, without removing any wrapper, so
/// compressed data is [`AssetKind::Gzip`] or [`AssetKind::Zstd`]. Only the
/// start of the data matters, except to tell a place from a model. A file
/// that can't be read is [`AssetKind::Unknown`]
pub fn sniff<'a>(source: impl Into<Source<'a>>) -> AssetKind {
    let source = source.into();
    // One byte more tells whether the start is the whole of it
    let Ok(start) = source.read_prefix(PAYLOAD_PREFIX_SIZE + 1) else {
        return AssetKind::Unknown;
    };
    let kind = sniff_prefix(&start);
    if !kind.is_document() {
        return kind;
    }

    let is_place = match source {
        Source::Bytes(mut data) => crate::rbx::is_place(&mut data),
        Source::Path(path) => std::fs::File::open(path)
            .is_ok_and(|file| crate::rbx::is_place(&mut std::io::BufReader::new(file))),
    };
    return if is_place { kind.as_place() } else { kind };
}

/// Recognize an existing payload without scanning documents for services
pub(crate) fn sniff_prefix(data: &[u8]) -> AssetKind {
    if data.starts_with(&gzip::MAGIC) {
        return AssetKind::Gzip;
    }
    if data.starts_with(&zstd::MAGIC) {
        return AssetKind::Zstd;
    }
    let prefix = &data[..data.len().min(PAYLOAD_PREFIX_SIZE)];
    return kind_of(prefix, prefix.len() == data.len());
}

/// The kind of a payload's start. `complete` says whether it is the whole
/// payload, which a JSON document is then checked against
fn kind_of(data: &[u8], complete: bool) -> AssetKind {
    let kind = binary_kind(data);
    if kind != AssetKind::Unknown {
        return kind;
    }
    return text_kind(data, complete);
}

/// The kind of a payload that a magic number at its start tells
fn binary_kind(data: &[u8]) -> AssetKind {
    let riff = |form: &[u8]| data.starts_with(b"RIFF") && data.get(8..12) == Some(form);
    let mp3_frame = data.len() >= 2 && data[0] == 0xff && matches!(data[1], 0xfb | 0xf3 | 0xf2);
    return if data.starts_with(b"\x89PNG\r\n\x1a\n") {
        AssetKind::Png
    } else if data.starts_with(b"\xff\xd8\xff") {
        AssetKind::Jpeg
    } else if data.starts_with(b"GIF87a") || data.starts_with(b"GIF89a") {
        AssetKind::Gif
    } else if riff(b"WEBP") {
        AssetKind::Webp
    } else if riff(b"WAVE") {
        AssetKind::Wav
    } else if data.starts_with(&KTX1_MAGIC) {
        AssetKind::Ktx1
    } else if data.starts_with(&KTX2_MAGIC) {
        AssetKind::Ktx2
    } else if data.starts_with(b"OggS") {
        AssetKind::Ogg
    } else if data.starts_with(b"fLaC") {
        AssetKind::Flac
    } else if data.starts_with(b"ID3") || mp3_frame {
        AssetKind::Mp3
    } else if data.starts_with(b"\0\x01\0\0") || data.starts_with(b"true") {
        AssetKind::Ttf
    } else if data.starts_with(b"OTTO") {
        AssetKind::Otf
    } else if data.starts_with(b"ttcf") {
        AssetKind::Ttc
    } else if crate::mesh::version(data).is_some() {
        AssetKind::Mesh
    } else if data.starts_with(crate::rbx::binary::MAGIC) {
        AssetKind::Rbxm
    } else {
        AssetKind::Unknown
    };
}

/// The kind of a payload that is text: an XML document, JSON or OBJ
fn text_kind(data: &[u8], complete: bool) -> AssetKind {
    let utf16 = data.starts_with(b"\xff\xfe") || data.starts_with(b"\xfe\xff");
    let text = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data);
    let text = text.trim_ascii_start();
    if text.starts_with(b"<") {
        return xml_kind(text);
    }
    if utf16 {
        return utf16_json_kind(data);
    }
    if text.starts_with(b"{") || text.starts_with(b"[") {
        return json_kind(text, complete);
    }
    if looks_like_obj(text) {
        return AssetKind::Obj;
    }
    return AssetKind::Unknown;
}

/// The kind of an XML document: a TexturePack when the first element under
/// a `roblox` root is a TexturePack's version or one of its maps, otherwise
/// an XML model
fn xml_kind(data: &[u8]) -> AssetKind {
    let mut reader = Reader::from_reader(data);
    let mut inside_root = false;
    loop {
        let (name, has_children) = match reader.read_event() {
            Ok(Event::Start(start)) => (start.local_name().as_ref().to_owned(), true),
            Ok(Event::Empty(start)) => (start.local_name().as_ref().to_owned(), false),
            Ok(Event::Eof) | Err(_) => return AssetKind::Unknown,
            Ok(_) => continue,
        };

        // The root must be Roblox's, and its first child tells the kind
        if !inside_root {
            if !has_children || !name.eq_ignore_ascii_case("roblox") {
                return AssetKind::Unknown;
            }
            inside_root = true;
            continue;
        }
        if crate::texture::pack::is_pack_element(&name) {
            return AssetKind::TexturePack;
        }
        return AssetKind::Rbxmx;
    }
}

/// Whether UTF-16 text after its byte order mark starts a JSON document
fn utf16_json_kind(data: &[u8]) -> AssetKind {
    let little_endian = data.starts_with(b"\xff\xfe");
    let first = data[2..]
        .as_chunks::<2>()
        .0
        .iter()
        .map(|pair| {
            if little_endian {
                u16::from_le_bytes(*pair)
            } else {
                u16::from_be_bytes(*pair)
            }
        })
        .find(|&unit| !matches!(unit, 0x20 | 0x09 | 0x0a | 0x0d));
    return match first {
        Some(0x7b | 0x5b) => AssetKind::Json,
        _ => AssetKind::Unknown,
    };
}

/// Whether text opening like JSON is JSON: the whole document parses, or
/// the part seen is UTF-8 when the rest was not read
fn json_kind(text: &[u8], complete: bool) -> AssetKind {
    if complete {
        return match serde_json::from_slice::<serde_json::Value>(text) {
            Ok(_) => AssetKind::Json,
            Err(_) => AssetKind::Unknown,
        };
    }

    // A prefix may end partway through a character
    return match std::str::from_utf8(text) {
        Ok(_) => AssetKind::Json,
        Err(error) if error.error_len().is_none() => AssetKind::Json,
        Err(_) => AssetKind::Unknown,
    };
}

/// Whether text starts like an OBJ model: its first line that is not blank
/// or a comment is a geometry or material statement
fn looks_like_obj(text: &[u8]) -> bool {
    const STATEMENTS: [&[u8]; 9] = [
        b"v", b"vn", b"vt", b"f", b"o", b"g", b"s", b"mtllib", b"usemtl",
    ];
    let Some(line) = text
        .split(|&byte| byte == b'\n')
        .map(<[u8]>::trim_ascii)
        .find(|line| !line.is_empty() && !line.starts_with(b"#"))
    else {
        return false;
    };
    let mut words = line.split(u8::is_ascii_whitespace);
    let keyword = words.next().unwrap_or_default();
    return STATEMENTS.contains(&keyword) && words.next().is_some();
}
