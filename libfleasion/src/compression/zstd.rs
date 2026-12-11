//! Zstandard frames, as KTX2 levels, RBXM chunks and Roblox CDN responses
//! carry them

use std::io::Read;

use ruzstd::decoding::StreamingDecoder;

use super::{CompressionError, Format};

/// The four bytes that open every Zstandard frame
pub const MAGIC: [u8; 4] = [0x28, 0xb5, 0x2f, 0xfd];

/// Decompress the first frame in `data`, refusing more than `max_size` bytes
/// of output
///
/// Bytes after the first frame are ignored, and a frame without a declared
/// content size is still accepted. Checksums are verified when the frame has
/// one.
pub fn decompress_frame(data: &[u8], max_size: usize) -> Result<Vec<u8>, CompressionError> {
    let malformed =
        |error: &dyn std::fmt::Display| CompressionError::malformed(Format::Zstd, error);
    let mut decoder = StreamingDecoder::new(data).map_err(|error| malformed(&error))?;

    // One byte past the limit tells an exact fit from an overflow
    let limit = u64::try_from(max_size)
        .unwrap_or(u64::MAX)
        .saturating_add(1);
    let mut output = Vec::new();
    decoder
        .by_ref()
        .take(limit)
        .read_to_end(&mut output)
        .map_err(|error| malformed(&error))?;

    if output.len() > max_size {
        return Err(CompressionError::TooLarge {
            format: Format::Zstd,
            limit: max_size,
        });
    }

    // The decoder computes the checksum but leaves comparing it to us
    let frame = decoder.into_frame_decoder();
    if !frame.is_finished() {
        return Err(malformed(&"the frame is cut short"));
    }
    if let (Some(stored), Some(calculated)) = (
        frame.get_checksum_from_data(),
        frame.get_calculated_checksum(),
    ) && stored != calculated
    {
        return Err(malformed(&"the checksum does not match"));
    }
    return Ok(output);
}
