//! Roblox textures: reading KTX and KTX2 containers, decoding the GPU formats
//! Roblox ships (ETC1, ETC2 and EAC, BC1 and BC3, uncompressed RGBA8, and
//! Basis through libktx), decoding ordinary images, and writing the
//! uncompressed RGBA8 KTX2 files with mip chains that Roblox accepts as
//! TexturePack replacements, ORM composites included
//!
//! ```
//! use libfleasion::texture::{MipmapMode, RgbaImage};
//!
//! let image = RgbaImage::new(2, 2, vec![255; 16])?;
//! let chain = image.mip_chain(MipmapMode::Color);
//! assert_eq!(chain.levels().len(), 2);
//! # Ok::<(), libfleasion::texture::TextureError>(())
//! ```
//!
//! Every computation reproduces the Python tools it replaced bit for bit,
//! including the Pillow resampling and the NumPy float32 arithmetic they
//! relied on, so a texture converts to the same bytes as before. Every
//! reader takes a [`Source`](crate::source::Source), data or a file, and
//! reads a texture as Roblox delivers it, after a CDN metadata header or
//! Zstandard or gzip compression. With the `python` feature, this is also
//! `libfleasion.texture`.

mod bc;
pub mod decode;
mod etc;
pub mod image;
pub mod ktx;
pub mod ktx2;
mod libktx;
pub mod mips;
pub mod orm;
pub mod pack;
#[cfg(feature = "python")]
pub(crate) mod python;
pub mod resample;
#[cfg(test)]
mod tests;

use std::fmt;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use crate::compression::CompressionError;
use crate::source::FileError;
use resample::Filter;

pub use decode::{decode_ktx, decode_texture_slot, encode_png, ktx_to_png};
pub use image::{composite_orm, decode_image, image_to_ktx2, image_to_png};
pub use ktx2::{Ktx2Info, MipChain};
pub use mips::MipmapMode;
pub use pack::{TextureMap, TexturePack, TexturePackEntry};

/// The most pixels a decoded image may have, as Pillow refuses past it.
/// Bounds the memory a hostile header can make a decoder allocate
pub const MAX_PIXELS: u64 = 178_956_970;

/// The largest a compressed texture file may decompress to
pub(crate) const MAX_WRAPPED_SIZE: usize = 256 << 20;

/// An image of tightly packed 8-bit RGBA pixels, row by row from the top
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.texture", frozen, eq)
)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RgbaImage {
    width: u32,
    height: u32,
    pixels: Vec<u8>,
}

impl RgbaImage {
    /// An image from its pixels, which must be exactly `width * height * 4`
    /// bytes, with neither side zero
    pub fn new(width: u32, height: u32, pixels: Vec<u8>) -> Result<Self, TextureError> {
        let expected = rgba_size(width, height)?;
        if width == 0 || height == 0 {
            return Err(TextureError::Invalid(format!(
                "invalid image dimensions {width}x{height}"
            )));
        }
        if pixels.len() != expected {
            return Err(TextureError::Invalid(format!(
                "RGBA buffer size mismatch: {} != {expected}",
                pixels.len()
            )));
        }
        return Ok(Self {
            width,
            height,
            pixels,
        });
    }

    pub const fn width(&self) -> u32 {
        self.width
    }

    pub const fn height(&self) -> u32 {
        self.height
    }

    pub fn pixels(&self) -> &[u8] {
        &self.pixels
    }

    pub fn into_pixels(self) -> Vec<u8> {
        self.pixels
    }

    /// This image resized bilinearly to `width` by `height`, as Pillow
    /// resizes a mode `RGBA` image, with premultiplied alpha
    pub fn resize(&self, width: u32, height: u32) -> Result<Self, TextureError> {
        if (width, height) == (self.width, self.height) {
            return Ok(self.clone());
        }
        if width == 0 || height == 0 {
            return Err(TextureError::Invalid(
                "cannot resize to an empty image".to_owned(),
            ));
        }
        rgba_size(width, height)?;
        let pixels = resample::resize_rgba8(
            &self.pixels,
            (self.width as usize, self.height as usize),
            (width as usize, height as usize),
            Filter::Bilinear,
        );
        return Self::new(width, height, pixels);
    }

    /// The full mip chain, level 0 first, filtered with `mode`
    pub fn mip_chain(&self, mode: MipmapMode) -> MipChain {
        MipChain::of_image(self, mode)
    }

    /// The full mip chain of this image as a packed ORM texture, level 0
    /// first. A `normal` map of the same size broadens the roughness mips by
    /// `roughness_variance_scale` times its variance
    pub fn orm_mip_chain(
        &self,
        normal: Option<&Self>,
        roughness_variance_scale: f32,
    ) -> Result<MipChain, TextureError> {
        let levels = orm::mip_chain(self, normal, roughness_variance_scale)?;
        return MipChain::new(self.width, self.height, levels);
    }

    /// The image as a PNG
    pub fn to_png(&self) -> Result<Vec<u8>, TextureError> {
        decode::encode_png(self)
    }

    /// An uncompressed RGBA8 KTX2 file of the image and its full mip chain,
    /// filtered with `mode`
    pub fn to_ktx2(&self, mode: MipmapMode) -> Vec<u8> {
        self.mip_chain(mode).to_ktx2()
    }
}

/// The byte size of a `width` by `height` RGBA8 image, refusing one with
/// more than [`MAX_PIXELS`] pixels
pub(crate) fn rgba_size(width: u32, height: u32) -> Result<usize, TextureError> {
    let pixels = u64::from(width) * u64::from(height);
    if pixels > MAX_PIXELS {
        return Err(TextureError::Invalid(format!(
            "image dimensions {width}x{height} exceed {MAX_PIXELS} pixels"
        )));
    }
    return usize::try_from(pixels * 4).map_err(|_| {
        TextureError::Invalid(format!("image dimensions {width}x{height} are too large"))
    });
}

/// Why a texture could not be read, decoded or written. Raised in Python as
/// `libfleasion.texture.TextureError`, a `ValueError`
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TextureError {
    /// The data is not a KTX or KTX2 texture
    NotKtx,
    /// The texture is valid, but in a format nothing here decodes
    Unsupported(String),
    /// The texture or an argument is malformed or out of range
    Invalid(String),
    /// A supercompressed level failed to decompress
    Compression(CompressionError),
    /// PNG encoding failed
    Png(String),
    /// The texture's file could not be read
    File(FileError),
}

impl fmt::Display for TextureError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NotKtx => f.write_str("not a KTX or KTX2 texture"),
            Self::Unsupported(detail) | Self::Invalid(detail) | Self::Png(detail) => {
                f.write_str(detail)
            }
            Self::Compression(error) => error.fmt(f),
            Self::File(error) => error.fmt(f),
        }
    }
}

impl std::error::Error for TextureError {}

impl From<FileError> for TextureError {
    fn from(error: FileError) -> Self {
        Self::File(error)
    }
}

impl From<CompressionError> for TextureError {
    fn from(error: CompressionError) -> Self {
        Self::Compression(error)
    }
}
