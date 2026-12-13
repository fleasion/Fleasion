//! The compression Roblox assets arrive in: LZ4 blocks in RBXM chunks and
//! Firefox session files, Zstandard frames, and gzip-wrapped assets
//!
//! ```
//! use libfleasion::compression::lz4;
//!
//! let data = b"hello hello hello hello hello";
//! let block = lz4::compress_block(data);
//! assert_eq!(lz4::decompress_block(&block, data.len())?, data);
//! # Ok::<(), libfleasion::compression::CompressionError>(())
//! ```
//!
//! Every decompressor is bounded, by a size the data declares or one the
//! caller gives, so a hostile size field or a compression bomb can't make it
//! allocate past that. With the `python` feature, this is also
//! `libfleasion.compression`.

pub mod gzip;
pub mod lz4;
#[cfg(feature = "python")]
pub(crate) mod python;
#[cfg(test)]
mod tests;
pub mod zstd;

use std::borrow::Cow;
use std::fmt;
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom};

use flate2::read::MultiGzDecoder;
use ruzstd::decoding::StreamingDecoder;

use crate::source::{FileError, Source};

/// The largest an asset may decompress to by default: larger than any
/// Roblox serves, small enough to refuse a compression bomb
pub const MAX_ASSET_SIZE: usize = 1 << 30;

/// Scan exceptionally long CDN headers in bounded windows
fn seek_payload(file: &mut std::fs::File) -> io::Result<()> {
    let mut window = vec![0; 64 * 1024];
    let mut offset = 0;
    let overlap = PAYLOAD_MAGICS
        .iter()
        .map(|magic| magic.len())
        .max()
        .unwrap_or(1)
        - 1;
    let mut kept = 0;
    loop {
        let n = file.read(&mut window[kept..])?;
        let len = kept + n;
        if let Some(start) = payload_offset(&window[..len]) {
            file.seek(SeekFrom::Start(offset + start as u64))?;
            return Ok(());
        }
        if n == 0 {
            file.rewind()?;
            return Ok(());
        }
        kept = overlap.min(len);
        window.copy_within(len - kept..len, 0);
        offset += (len - kept) as u64;
    }
}

/// The magic of the metadata header Roblox's CDN cache puts before an
/// asset, holding its URL and HTTP headers
pub(crate) const METADATA_MAGIC: &[u8] = b"RBXH";

/// The starts of the payloads a metadata header can precede. All are long
/// enough not to turn up by chance among the header's own bytes
const PAYLOAD_MAGICS: [&[u8]; 7] = [
    b"<?xml ",
    b"\x1f\x8b\x08",
    b"<roblox",
    b"version ",
    b"\xabKTX 11\xbb\r\n\x1a\n",
    b"\xabKTX 20\xbb\r\n\x1a\n",
    &zstd::MAGIC,
];

/// The payload of an asset as Roblox delivers it, after any CDN metadata
/// header, a Zstandard frame and a gzip wrapper, in that order. Data
/// without any of them is returned as it is. Each decompression is bounded
/// by `max_size`
pub fn unwrap(data: &[u8], max_size: usize) -> Result<Cow<'_, [u8]>, CompressionError> {
    let mut data = Cow::Borrowed(strip_metadata(data));
    if data.starts_with(&zstd::MAGIC) {
        data = Cow::Owned(zstd::decompress_frame(&data, max_size)?);
    }
    if data.starts_with(&gzip::MAGIC) {
        data = Cow::Owned(gzip::decompress(&data, max_size)?);
    }
    return Ok(data);
}

/// At most the first `limit` bytes of the payload [`unwrap`] would give.
/// A cut-off or damaged wrapper gives what decompressed before the damage,
/// so the start of a file is enough to see what its payload starts with
pub fn unwrap_prefix(data: &[u8], limit: usize) -> Cow<'_, [u8]> {
    let mut data = Cow::Borrowed(strip_metadata(data));
    if data.starts_with(&zstd::MAGIC) {
        data = Cow::Owned(zstd::decompress_prefix(&data, limit));
    }
    if data.starts_with(&gzip::MAGIC) {
        data = Cow::Owned(gzip::decompress_prefix(&data, limit));
    }
    if data.len() > limit {
        data = Cow::Owned(data[..limit].to_vec());
    }
    return data;
}

/// A reader over the payload [`unwrap`] would give, decompressing as it is
/// read, so a caller can look through a large asset without holding it
/// whole. A file is opened and read only as far as the caller reads. A
/// damaged wrapper reads as an error where the damage is, as it would to
/// [`unwrap`]
pub fn payload_reader<'a>(source: Source<'a>) -> Result<Box<dyn BufRead + 'a>, FileError> {
    let raw: Box<dyn Read + 'a> = match source {
        Source::Bytes(data) => Box::new(strip_metadata(data)),
        Source::Path(path) => {
            let open = || -> io::Result<std::fs::File> {
                let mut file = std::fs::File::open(path)?;
                let mut magic = [0; METADATA_MAGIC.len()];
                let header = file.read_exact(&mut magic).is_ok() && magic == METADATA_MAGIC;
                file.rewind()?;
                if header {
                    seek_payload(&mut file)?;
                }
                return Ok(file);
            };
            Box::new(open().map_err(|error| FileError::new(path, &error))?)
        }
    };

    // A Zstandard frame comes before a gzip wrapper, as in `unwrap`
    let mut reader: Box<dyn BufRead + 'a> = Box::new(BufReader::new(raw));
    if starts_with(&mut *reader, &zstd::MAGIC) {
        reader = match StreamingDecoder::new(reader) {
            Ok(decoder) => Box::new(BufReader::new(decoder)),
            Err(_) => Box::new(io::empty()),
        };
    }
    if starts_with(&mut *reader, &gzip::MAGIC) {
        reader = Box::new(BufReader::new(MultiGzDecoder::new(reader)));
    }
    return Ok(reader);
}

/// Whether what a reader holds next starts with `magic`, without consuming it
fn starts_with(reader: &mut dyn BufRead, magic: &[u8]) -> bool {
    return reader
        .fill_buf()
        .is_ok_and(|buffer| buffer.starts_with(magic));
}

/// The data from the first known payload after a CDN metadata header, or
/// the data itself if it has no header or no payload follows one. The
/// payload stays compressed if it was
pub fn strip_metadata(data: &[u8]) -> &[u8] {
    if !data.starts_with(METADATA_MAGIC) {
        return data;
    }
    return payload_offset(data).map_or(data, |start| &data[start..]);
}

fn payload_offset(data: &[u8]) -> Option<usize> {
    PAYLOAD_MAGICS
        .iter()
        .filter_map(|magic| memchr::memmem::find(data, magic))
        .min()
}

/// A compression format, named in errors
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Lz4,
    Zstd,
    Gzip,
}

impl fmt::Display for Format {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Lz4 => "LZ4",
            Self::Zstd => "Zstandard",
            Self::Gzip => "gzip",
        })
    }
}

/// Why data could not be decompressed. Raised in Python as
/// `libfleasion.compression.DecompressionError`, a `ValueError`
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CompressionError {
    /// The data is malformed or cut short
    Malformed { format: Format, detail: String },
    /// The data decompressed to a size other than the one declared for it
    SizeMismatch { expected: usize, actual: usize },
    /// The data would decompress past the largest size allowed
    TooLarge { format: Format, limit: usize },
}

impl CompressionError {
    fn malformed(format: Format, detail: impl fmt::Display) -> Self {
        Self::Malformed {
            format,
            detail: detail.to_string(),
        }
    }
}

impl fmt::Display for CompressionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Malformed { format, detail } => write!(f, "{format} data is malformed: {detail}"),
            Self::SizeMismatch { expected, actual } => {
                write!(
                    f,
                    "LZ4 block decompressed to {actual} bytes, not {expected}"
                )
            }
            Self::TooLarge { format, limit } => {
                write!(f, "{format} data decompresses past {limit} bytes")
            }
        }
    }
}

impl std::error::Error for CompressionError {}
