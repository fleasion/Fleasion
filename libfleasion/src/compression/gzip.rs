//! gzip, which Roblox's CDN and Fleasion's cache wrap documents and meshes in

use std::borrow::Cow;
use std::io::Read;

use flate2::read::MultiGzDecoder;

use super::{CompressionError, Format};

/// The two bytes that open every gzip member
pub const MAGIC: [u8; 2] = [0x1f, 0x8b];

/// Whether data starts with a whole gzip header. Its fixed fields hold few
/// values, which tells it from the same first bytes turning up by chance
pub(super) fn is_header(data: &[u8]) -> bool {
    let Some(&[_, _, method, flags, _, _, _, _, level, system]) = data.first_chunk::<10>() else {
        return false;
    };
    return data.starts_with(&MAGIC)
        && method == 8
        && flags & 0xe0 == 0
        && matches!(level, 0 | 2 | 4)
        && matches!(system, 0..=13 | 255);
}

/// Decompress every member in `data`, refusing more than `max_size` bytes of
/// output
pub fn decompress(data: &[u8], max_size: usize) -> Result<Vec<u8>, CompressionError> {
    // One byte past the limit tells an exact fit from an overflow
    let limit = u64::try_from(max_size)
        .unwrap_or(u64::MAX)
        .saturating_add(1);
    let mut output = Vec::new();
    MultiGzDecoder::new(data)
        .take(limit)
        .read_to_end(&mut output)
        .map_err(|error| CompressionError::malformed(Format::Gzip, error))?;

    if output.len() > max_size {
        return Err(CompressionError::TooLarge {
            format: Format::Gzip,
            limit: max_size,
        });
    }
    return Ok(output);
}

/// Up to `limit` bytes decompressed from the start of `data`, stopping
/// quietly where the data is cut off or damaged
pub fn decompress_prefix(data: &[u8], limit: usize) -> Vec<u8> {
    let mut output = Vec::new();

    // Bytes decoded before an error are kept, as a prefix needs no more
    let _ = MultiGzDecoder::new(data)
        .take(limit as u64)
        .read_to_end(&mut output);
    return output;
}

/// The data decompressed when it starts like gzip, otherwise as it is
pub fn decompress_if_gzip(data: &[u8], max_size: usize) -> Result<Cow<'_, [u8]>, CompressionError> {
    if data.starts_with(&MAGIC) {
        return Ok(Cow::Owned(decompress(data, max_size)?));
    }
    return Ok(Cow::Borrowed(data));
}
