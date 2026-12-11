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
//! allocate past that. With the `python` feature, the LZ4 functions are also
//! in `libfleasion.compression`.

pub mod gzip;
pub mod lz4;
#[cfg(feature = "python")]
pub(crate) mod python;
#[cfg(test)]
mod tests;
pub mod zstd;

use std::fmt;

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
