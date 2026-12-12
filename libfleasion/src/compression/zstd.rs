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
/// content size is still accepted. A declared content size and a checksum
/// are verified when the frame has them, as libzstd does.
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

    // A content size is declared by its flag, or implied by a single segment
    let descriptor = data.get(4).copied().unwrap_or(0);
    let declares_size = descriptor >> 6 != 0 || descriptor & 0x20 != 0;
    if declares_size && frame.content_size() != output.len() as u64 {
        return Err(malformed(
            &"the content size does not match the frame header",
        ));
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

/// Up to `limit` bytes decompressed from the start of the first frame in
/// `data`, stopping quietly where the data is cut off or damaged
pub fn decompress_prefix(data: &[u8], limit: usize) -> Vec<u8> {
    let mut output = Vec::new();
    let Ok(decoder) = StreamingDecoder::new(data) else {
        return output;
    };

    // Bytes decoded before an error are kept, as a prefix needs no more
    let _ = decoder.take(limit as u64).read_to_end(&mut output);
    return output;
}
