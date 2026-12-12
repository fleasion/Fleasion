//! Decoding KTX and KTX2 textures to RGBA, and to PNG
//!
//! KTX 1 holds ETC1, ETC2 or EAC data. A KTX2 texture is tried, in order, as
//! uncompressed RGBA8, as ETC2 (raw or Zstandard-supercompressed, as Roblox's
//! Android and Sober TexturePack streams carry it), and through libktx as
//! Basis. A TexturePack slot is first tried as BC1 or BC3.

use super::MAX_WRAPPED_SIZE;
use super::ktx::{
    KTX1_MAGIC, KTX2_MAGIC, Ktx2Header, Ktx2Level, clamped_slice, ktx2_value, strip_prefix, u32_at,
    u64_at,
};
use super::libktx::libktx;
use super::{RgbaImage, TextureError, bc, etc, ktx2, rgba_size};
use crate::compression::{self, zstd};
use crate::source::Source;

// GL internal formats a KTX 1 texture may hold
const GL_RGB8_ETC1: u32 = 0x8d64;
const GL_RGB8_ETC2: u32 = 0x9274;
const GL_SRGB8_ETC2: u32 = 0x9275;
const GL_RGB8_PUNCHTHROUGH_ALPHA1_ETC2: u32 = 0x9276;
const GL_SRGB8_PUNCHTHROUGH_ALPHA1_ETC2: u32 = 0x9277;
const GL_RGBA8_ETC2_EAC: u32 = 0x9278;
const GL_SRGB8_ALPHA8_ETC2_EAC: u32 = 0x9279;

// Vulkan formats Roblox's KTX2 textures use
const VK_BC1_RGB_UNORM: u32 = 131;
const VK_BC3_UNORM: u32 = 137;
const VK_ETC2_RGB_UNORM: u32 = 147;
const VK_ETC2_RGB_SRGB: u32 = 148;
const VK_ETC2_RGBA1_UNORM: u32 = 149;
const VK_ETC2_RGBA1_SRGB: u32 = 150;
const VK_ETC2_RGBA8_UNORM: u32 = 151;
const VK_ETC2_RGBA8_SRGB: u32 = 152;

const SUPERCOMPRESSION_NONE: u32 = 0;
const SUPERCOMPRESSION_ZSTD: u32 = 2;

/// The largest Zstandard-supercompressed BC level accepted
const MAX_BC_LEVEL_SIZE: usize = 64 * 1024 * 1024;

/// How an ETC image's blocks are laid out
#[derive(Clone, Copy, PartialEq, Eq)]
enum EtcLayout {
    Rgb,
    Punchthrough,
    Rgba,
}

impl EtcLayout {
    const fn block_size(self) -> usize {
        match self {
            Self::Rgba => 16,
            Self::Rgb | Self::Punchthrough => 8,
        }
    }

    /// Decode blocks covering the image padded to whole blocks
    fn decode(self, data: &[u8], padded_width: usize, padded_height: usize) -> Vec<u8> {
        match self {
            Self::Rgb => etc::decode_rgb(data, padded_width, padded_height, false),
            Self::Punchthrough => etc::decode_rgb(data, padded_width, padded_height, true),
            Self::Rgba => etc::decode_rgba(data, padded_width, padded_height),
        }
    }
}

/// Crop a decoded image padded to whole blocks down to its real size
fn crop(
    pixels: &[u8],
    padded_width: usize,
    width: u32,
    height: u32,
) -> Result<RgbaImage, TextureError> {
    let row = width as usize * 4;
    let mut cropped = Vec::with_capacity(rgba_size(width, height)?);
    for line in pixels.chunks_exact(padded_width * 4).take(height as usize) {
        cropped.extend_from_slice(&line[..row]);
    }
    return RgbaImage::new(width, height, cropped);
}

/// The padded size of an ETC image, refusing ones too large to decode
fn padded_size(width: u32, height: u32) -> Result<(usize, usize), TextureError> {
    let padded = |side: u32| side.div_ceil(4).saturating_mul(4);
    rgba_size(padded(width), padded(height))?;
    return Ok((padded(width) as usize, padded(height) as usize));
}

/// Decode a KTX 1 texture of ETC1, ETC2 or EAC data
fn decode_ktx1(data: &[u8]) -> Result<RgbaImage, TextureError> {
    let invalid = |detail: &str| TextureError::Invalid(format!("KTX1 {detail}"));
    if data.len() < 64 {
        return Err(invalid("header is truncated"));
    }
    let field = |offset| u32_at(data, offset).ok_or_else(|| invalid("header is truncated"));
    let format = field(28)?;
    let width = field(36)?;
    let height = field(40)?;
    let kv_size = field(60)?;

    let image_offset = 64 + kv_size as usize;
    let image_size = u32_at(data, image_offset).ok_or_else(|| invalid("image data is missing"))?;
    let image = clamped_slice(data, image_offset as u64 + 4, u64::from(image_size));
    if width == 0 || height == 0 {
        return Err(invalid("texture has no pixels"));
    }

    let layout = match format {
        GL_RGB8_ETC1 | GL_RGB8_ETC2 | GL_SRGB8_ETC2 => EtcLayout::Rgb,
        GL_RGB8_PUNCHTHROUGH_ALPHA1_ETC2 | GL_SRGB8_PUNCHTHROUGH_ALPHA1_ETC2 => {
            EtcLayout::Punchthrough
        }
        GL_RGBA8_ETC2_EAC | GL_SRGB8_ALPHA8_ETC2_EAC => EtcLayout::Rgba,
        _ => {
            return Err(TextureError::Unsupported(format!(
                "unsupported KTX1 glInternalFormat 0x{format:X}"
            )));
        }
    };
    let (padded_width, padded_height) = padded_size(width, height)?;
    let pixels = layout.decode(image, padded_width, padded_height);
    return crop(&pixels, padded_width, width, height);
}

/// Level 0 of a 2D ETC2 KTX2 texture, or `None` for any other kind
fn decode_ktx2_etc(data: &[u8]) -> Option<RgbaImage> {
    let header = Ktx2Header::read(data)?;
    let level = Ktx2Level::read(data, 0)?;
    let layout = match header.vk_format {
        VK_ETC2_RGB_UNORM | VK_ETC2_RGB_SRGB => EtcLayout::Rgb,
        VK_ETC2_RGBA1_UNORM | VK_ETC2_RGBA1_SRGB => EtcLayout::Punchthrough,
        VK_ETC2_RGBA8_UNORM | VK_ETC2_RGBA8_SRGB => EtcLayout::Rgba,
        _ => return None,
    };
    let index_end = 80 + 24 * u64::from(header.level_count);
    let valid = header.width > 0
        && header.height > 0
        && header.depth == 0
        && header.layer_count == 0
        && header.face_count == 1
        && header.level_count > 0
        && header.type_size == 1
        && matches!(
            header.supercompression,
            SUPERCOMPRESSION_NONE | SUPERCOMPRESSION_ZSTD
        )
        && level.offset >= index_end
        && level.offset.checked_add(level.byte_length)? <= data.len() as u64;
    if !valid {
        return None;
    }

    let (padded_width, padded_height) = padded_size(header.width, header.height).ok()?;
    let expected = (padded_width / 4) * (padded_height / 4) * layout.block_size();
    if level.uncompressed_length != expected as u64 {
        return None;
    }
    let stored = clamped_slice(data, level.offset, level.byte_length);
    let blocks = if header.supercompression == SUPERCOMPRESSION_ZSTD {
        zstd::decompress_frame(stored, expected).ok()?
    } else if level.byte_length != level.uncompressed_length {
        return None;
    } else {
        stored.to_vec()
    };
    if blocks.len() != expected {
        return None;
    }

    let mut pixels = layout.decode(&blocks, padded_width, padded_height);
    if ktx2_value(data, b"colorSpace") == Some(b"Gamma2YCoCg".as_slice()) {
        etc::gamma2_ycocg_to_rgb(&mut pixels);
    }
    return crop(&pixels, padded_width, header.width, header.height).ok();
}

/// Decode a KTX2 texture through every decoder in turn
fn decode_ktx2(data: &[u8]) -> Result<RgbaImage, TextureError> {
    if let Some((mut levels, width, height)) = ktx2::parse_rgba8(data) {
        return RgbaImage::new(width, height, levels.swap_remove(0));
    }
    if let Some(image) = decode_ktx2_etc(data) {
        return Ok(image);
    }
    let Some(libktx) = libktx() else {
        return Err(TextureError::Unsupported(
            "KTX2 format needs libktx, which is not installed".to_owned(),
        ));
    };
    return libktx.transcode_rgba(data).ok_or_else(|| {
        TextureError::Unsupported("libktx could not transcode this KTX2 texture".to_owned())
    });
}

/// Decode a KTX or KTX2 texture's base level to RGBA, after any short
/// wrapper before its magic. Basis textures are transcoded through libktx,
/// where it is available
pub fn decode_ktx<'a>(source: impl Into<Source<'a>>) -> Result<RgbaImage, TextureError> {
    let data = source.into().read()?;
    let unwrapped = compression::unwrap(&data, MAX_WRAPPED_SIZE)?;
    let data = unwrapped.as_ref();
    let data = if data.starts_with(&KTX1_MAGIC) || data.starts_with(&KTX2_MAGIC) {
        data
    } else {
        strip_prefix(data).ok_or(TextureError::NotKtx)?
    };
    if data.starts_with(&KTX1_MAGIC) {
        return decode_ktx1(data);
    }
    return decode_ktx2(data);
}

/// Encode RGBA pixels as a PNG
pub fn encode_png(image: &RgbaImage) -> Result<Vec<u8>, TextureError> {
    let png_error = |error: png::EncodingError| TextureError::Png(error.to_string());
    let mut output = Vec::new();
    let mut encoder = png::Encoder::new(&mut output, image.width(), image.height());
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    let mut writer = encoder.write_header().map_err(png_error)?;
    writer.write_image_data(image.pixels()).map_err(png_error)?;
    writer.finish().map_err(png_error)?;
    return Ok(output);
}

/// Decode a KTX or KTX2 texture's base level to a PNG
pub fn ktx_to_png<'a>(source: impl Into<Source<'a>>) -> Result<Vec<u8>, TextureError> {
    return encode_png(&decode_ktx(source)?);
}

/// What became of trying a KTX2 texture as BC1 or BC3
enum BcAttempt {
    Decoded(RgbaImage),
    /// Not a BC texture this reads, so other decoders may try
    NotBc,
}

/// The base level of a BC1 or BC3 KTX2 texture, raw or Zstandard
/// supercompressed. A failure once the level is known to be BC data is an
/// error, as it was for the Python version
fn decode_ktx2_bc(data: &[u8]) -> Result<BcAttempt, TextureError> {
    if data.len() < 96 {
        return Ok(BcAttempt::NotBc);
    }
    let Some(header) = Ktx2Header::read(data) else {
        return Ok(BcAttempt::NotBc);
    };
    if header.width == 0 || header.height == 0 {
        return Ok(BcAttempt::NotBc);
    }

    // The first level index entry is always just after the fixed header
    let offset = u64_at(data, 80).unwrap_or(0);
    let length = u64_at(data, 88).unwrap_or(0);
    let stored = clamped_slice(data, offset, length);
    let level = match header.supercompression {
        SUPERCOMPRESSION_ZSTD => zstd::decompress_frame(stored, MAX_BC_LEVEL_SIZE)?,
        SUPERCOMPRESSION_NONE => stored.to_vec(),
        _ => return Ok(BcAttempt::NotBc),
    };
    let bc3 = match header.vk_format {
        VK_BC1_RGB_UNORM => false,
        VK_BC3_UNORM => true,
        _ => return Ok(BcAttempt::NotBc),
    };

    rgba_size(header.width, header.height)?;
    let pixels = bc::decode(&level, header.width as usize, header.height as usize, bc3)?;
    return Ok(BcAttempt::Decoded(RgbaImage::new(
        header.width,
        header.height,
        pixels,
    )?));
}

/// Decode a TexturePack slot texture's base level to RGBA, or `None` when it
/// is not KTX or KTX2 at all, so it may be an ordinary image
///
/// After any short wrapper, a KTX2 texture is first tried as BC1 or BC3,
/// then as anything [`decode_ktx`] reads.
pub fn decode_texture_slot<'a>(
    source: impl Into<Source<'a>>,
) -> Result<Option<RgbaImage>, TextureError> {
    let data = source.into().read()?;
    let data = compression::unwrap(&data, MAX_WRAPPED_SIZE)?;
    let Some(texture) = strip_prefix(&data) else {
        return Ok(None);
    };
    if texture.starts_with(&KTX2_MAGIC)
        && let BcAttempt::Decoded(image) = decode_ktx2_bc(texture)?
    {
        return Ok(Some(image));
    }
    return decode_ktx(texture).map(Some);
}
