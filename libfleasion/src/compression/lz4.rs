//! Raw LZ4 blocks, without the LZ4 frame format: RBXM chunks store them with
//! their size in the chunk header, and Firefox session files after a 4-byte
//! little-endian size

use super::{CompressionError, Format};

/// One literal byte and one more length byte per 255 output bytes bound how
/// far a block can expand, so a declared size past this is impossible
const MAX_EXPANSION: usize = 255;

/// Compress `data` into one block, without a size prefix
pub fn compress_block(data: &[u8]) -> Vec<u8> {
    lz4_flex::block::compress(data)
}

/// Decompress a block that must decompress to exactly `uncompressed_size`
/// bytes, as an RBXM chunk declares
pub fn decompress_block(
    block: &[u8],
    uncompressed_size: usize,
) -> Result<Vec<u8>, CompressionError> {
    // Refuse a size the block can't reach before allocating for it
    if uncompressed_size > block.len().saturating_mul(MAX_EXPANSION) {
        return Err(CompressionError::malformed(
            Format::Lz4,
            format_args!(
                "a {}-byte block cannot hold {uncompressed_size} bytes",
                block.len()
            ),
        ));
    }

    let mut output = vec![0; uncompressed_size];
    let written = lz4_flex::block::decompress_into(block, &mut output)
        .map_err(|error| CompressionError::malformed(Format::Lz4, error))?;
    if written != uncompressed_size {
        return Err(CompressionError::SizeMismatch {
            expected: uncompressed_size,
            actual: written,
        });
    }
    return Ok(output);
}

/// Decompress a block that follows its 4-byte little-endian uncompressed
/// size, as `lz4.block` writes by default, refusing more than `max_size`
/// bytes of output
pub fn decompress_size_prepended(
    data: &[u8],
    max_size: usize,
) -> Result<Vec<u8>, CompressionError> {
    let (size, block) = lz4_flex::block::uncompressed_size(data)
        .map_err(|error| CompressionError::malformed(Format::Lz4, error))?;
    if size > max_size {
        return Err(CompressionError::TooLarge {
            format: Format::Lz4,
            limit: max_size,
        });
    }
    return decompress_block(block, size);
}
