//! Ordinary images and KTX textures alike: decoding any image a user or
//! Roblox supplies to RGBA, converting one to an RGBA8 KTX2 file, and
//! compositing a TexturePack's packed ORM texture from per-map images
//!
//! PNG, JPEG, GIF, WebP, BMP and TGA are decoded by the `image` crate, the
//! first frame of an animation only. KTX and KTX2 go through
//! [`decode_texture_slot`](super::decode_texture_slot), so a captured
//! TexturePack slot decodes like any other image.

use std::io::Cursor;

use ::image::{DynamicImage, ImageDecoder as _, ImageError, ImageFormat, ImageReader, Limits};

use super::ktx::strip_prefix;
use super::resample::{self, Filter};
use super::{
    MAX_PIXELS, MAX_WRAPPED_SIZE, MipmapMode, RgbaImage, TextureError, TextureMap, decode, orm,
    rgba_size,
};
use crate::compression;
use crate::source::Source;

/// The width and height of the ORM texture composited when there is no
/// baseline to start from
pub const DEFAULT_ORM_SIZE: u32 = 512;

/// Every texel of the ORM texture composited when there is no baseline: not
/// metallic, fully rough, not emissive and at neutral height
pub const DEFAULT_ORM_TEXEL: [u8; 4] = [0, 255, 0, 128];

/// Decode an image to RGBA, from data or a file
///
/// The data may be wrapped as Roblox delivers it. KTX and KTX2 textures
/// decode their base level, and anything else is read by the `image` crate,
/// which picks the format from the data, or for TGA, which has no magic,
/// from the file's extension.
pub fn decode_image<'a>(source: impl Into<Source<'a>>) -> Result<RgbaImage, TextureError> {
    let source = source.into();
    let data = source.read()?;
    let data = compression::unwrap(&data, MAX_WRAPPED_SIZE)?;
    return decode_unwrapped(&data, source);
}

/// An unwrapped image's pixels, with the source it came from for a file's extension
fn decode_unwrapped(data: &[u8], source: Source<'_>) -> Result<RgbaImage, TextureError> {
    if strip_prefix(data).is_some() {
        return decode::decode_texture_slot(data)?.ok_or(TextureError::NotKtx);
    }
    let extension_format = match source {
        Source::Path(path) => ImageFormat::from_path(path).ok(),
        Source::Bytes(_) => None,
    };
    return decode_raster(data, extension_format);
}

/// The signature every PNG file starts with
const PNG_SIGNATURE: &[u8] = b"\x89PNG\r\n\x1a\n";

/// An image as a PNG file, from data or a file of anything [`decode_image`]
/// reads
///
/// A PNG is returned as it is, unwrapped but not re-encoded, so it keeps
/// its own color type and metadata. Anything else is decoded and encoded
/// as an RGBA PNG.
pub fn image_to_png<'a>(source: impl Into<Source<'a>>) -> Result<Vec<u8>, TextureError> {
    let source = source.into();
    let data = source.read()?;
    let data = compression::unwrap(&data, MAX_WRAPPED_SIZE)?;
    if data.starts_with(PNG_SIGNATURE) {
        return Ok(data.into_owned());
    }
    return decode_unwrapped(&data, source)?.to_png();
}

/// An uncompressed RGBA8 KTX2 file of an image and its full mip chain,
/// filtered with `mode`, from data or a file of anything [`decode_image`]
/// reads
pub fn image_to_ktx2<'a>(
    source: impl Into<Source<'a>>,
    mode: MipmapMode,
) -> Result<Vec<u8>, TextureError> {
    return Ok(decode_image(source)?.to_ktx2(mode));
}

/// An uncompressed RGBA8 KTX2 file of a packed ORM texture, with its
/// Roblox-style mip chain
///
/// Starts from `baseline`, the captured ORM slot, or from a
/// [`DEFAULT_ORM_SIZE`] square of [`DEFAULT_ORM_TEXEL`] when there is none
/// or it does not decode. Each of `maps` then replaces one channel: with the
/// red channel, or only channel, of its image, resized bilinearly to the
/// baseline's size, or, for `None`, with the map's cleared value:
/// metalness, roughness and emissive 0, and height 128. A map image that
/// does not decode is an error, as is a map not stored in the ORM texture.
///
/// `normal`, the replacement or captured normal map, drives the roughness
/// mips' normal-variance broadening; one that does not decode is ignored.
pub fn composite_orm<'a>(
    baseline: Option<Source<'a>>,
    maps: &[(TextureMap, Option<Source<'a>>)],
    normal: Option<Source<'a>>,
) -> Result<Vec<u8>, TextureError> {
    if maps.is_empty() {
        return Err(TextureError::Invalid(
            "an ORM composite needs at least one map".to_owned(),
        ));
    }

    // The baseline, or the default texture in its place
    let baseline = baseline.and_then(|source| decode_image(source).ok());
    let (width, height) = baseline
        .as_ref()
        .map_or((DEFAULT_ORM_SIZE, DEFAULT_ORM_SIZE), |image| {
            (image.width(), image.height())
        });
    let mut pixels = match baseline {
        Some(image) => image.into_pixels(),
        None => DEFAULT_ORM_TEXEL.repeat(rgba_size(width, height)? / 4),
    };

    // Each map's channel, from its image or cleared
    for (map, source) in maps {
        let channel = map.orm_channel().ok_or_else(|| {
            TextureError::Invalid(format!(
                "the {} map is a texture of its own, not part of the ORM texture",
                map.name()
            ))
        })?;
        let values = match source {
            Some(source) => red_channel(*source, width, height)?,
            None => vec![cleared_value(*map); width as usize * height as usize],
        };
        for (texel, value) in pixels.as_chunks_mut::<4>().0.iter_mut().zip(values) {
            texel[channel] = value;
        }
    }

    // The normal map, resized to the ORM texture's size
    let normal = normal
        .and_then(|source| decode_image(source).ok())
        .map(|image| image.resize(width, height))
        .transpose()?;

    let orm = RgbaImage::new(width, height, pixels)?;
    let chain = orm.orm_mip_chain(normal.as_ref(), orm::DEFAULT_ROUGHNESS_VARIANCE_SCALE)?;
    return Ok(chain.to_ktx2());
}

/// The value a cleared ORM map's channel takes
const fn cleared_value(map: TextureMap) -> u8 {
    return match map {
        TextureMap::Height => 128,
        _ => 0,
    };
}

/// The red channel of an image, which is its gray level for a grayscale
/// one, resized bilinearly to `width` by `height`
fn red_channel(source: Source<'_>, width: u32, height: u32) -> Result<Vec<u8>, TextureError> {
    let image = decode_image(source)?;
    let size = (image.width() as usize, image.height() as usize);
    let red: Vec<u8> = image
        .pixels()
        .as_chunks::<4>()
        .0
        .iter()
        .map(|texel| texel[0])
        .collect();
    if size == (width as usize, height as usize) {
        return Ok(red);
    }
    return Ok(resample::resize_gray8(
        &red,
        size,
        (width as usize, height as usize),
        Filter::Bilinear,
    ));
}

/// Decode a PNG, JPEG, GIF, WebP, BMP or TGA image, refusing one with more
/// than [`MAX_PIXELS`] pixels before decoding it
fn decode_raster(data: &[u8], fallback: Option<ImageFormat>) -> Result<RgbaImage, TextureError> {
    let mut reader = ImageReader::new(Cursor::new(data))
        .with_guessed_format()
        .map_err(|error| TextureError::Invalid(error.to_string()))?;
    if reader.format().is_none()
        && let Some(format) = fallback
    {
        reader.set_format(format);
    }
    if reader.format().is_none() {
        return Err(TextureError::Unsupported(
            "not an image format this decodes".to_owned(),
        ));
    }

    // Room for the largest image allowed at 16 bits a channel
    let mut limits = Limits::default();
    limits.max_alloc = Some(MAX_PIXELS * 8);
    reader.limits(limits);

    let decoder = reader.into_decoder().map_err(image_error)?;
    let (width, height) = decoder.dimensions();
    rgba_size(width, height)?;
    let image = DynamicImage::from_decoder(decoder).map_err(image_error)?;
    return RgbaImage::new(width, height, image.into_rgba8().into_raw());
}

/// A texture error for an `image` crate error
fn image_error(error: ImageError) -> TextureError {
    return match error {
        ImageError::Unsupported(error) => TextureError::Unsupported(error.to_string()),
        error => TextureError::Invalid(error.to_string()),
    };
}
