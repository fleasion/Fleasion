//! The Python side of textures: the exception, conversions, GIL-free
//! functions over bytes and the `libfleasion.texture` module

use std::path::PathBuf;

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;

use super::ktx2::Levels;
use super::resample::{self, Filter};
use super::{MipmapMode, RgbaImage, decode, ktx, ktx2, mips, orm};
use crate::python::PySource;

create_exception!(
    libfleasion.texture,
    TextureError,
    PyValueError,
    "A texture is not KTX, is in a format nothing here decodes, or is malformed."
);

impl From<super::TextureError> for PyErr {
    fn from(error: super::TextureError) -> Self {
        return match error {
            super::TextureError::File(error) => error.into(),
            error => TextureError::new_err(error.to_string()),
        };
    }
}

#[pymethods]
impl MipmapMode {
    /// The mode's name: `color`, `linear` or `normal`
    fn __str__(&self) -> &'static str {
        self.name()
    }
}

/// An image as Python passes it: tightly packed RGBA bytes and their size
fn image(pixels: &[u8], width: u32, height: u32) -> Result<RgbaImage, super::TextureError> {
    RgbaImage::new(width, height, pixels.to_vec())
}

/// An image as Python receives it
fn parts(image: RgbaImage) -> (Vec<u8>, u32, u32) {
    let (width, height) = (image.width(), image.height());
    (image.into_pixels(), width, height)
}

/// The KTX or KTX2 data after any short wrapper before its magic
#[pyfunction]
fn strip_ktx_prefix(data: &[u8]) -> Option<&[u8]> {
    ktx::strip_prefix(data)
}

/// Decode a KTX or KTX2 texture's base level to RGBA, from data or a file,
/// without the GIL
#[pyfunction]
fn decode_ktx(
    py: Python<'_>,
    source: PySource,
) -> Result<(Vec<u8>, u32, u32), super::TextureError> {
    py.detach(|| decode::decode_ktx(source.as_source()).map(parts))
}

/// Decode a KTX or KTX2 texture's base level to a PNG, or `None` once
/// written to `out`, without the GIL
#[pyfunction(signature = (source, *, out = None))]
fn ktx_to_png(py: Python<'_>, source: PySource, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(decode::ktx_to_png(source.as_source())?, out.as_deref()))
}

/// Decode a TexturePack slot texture to RGBA, from data or a file, or
/// `None` when it is not KTX, without the GIL
#[pyfunction]
fn decode_texture_slot(
    py: Python<'_>,
    source: PySource,
) -> Result<Option<(Vec<u8>, u32, u32)>, super::TextureError> {
    py.detach(|| decode::decode_texture_slot(source.as_source()).map(|image| image.map(parts)))
}

/// Encode RGBA pixels as a PNG, or `None` once written to `out`, without
/// the GIL
#[pyfunction(signature = (rgba, width, height, *, out = None))]
fn encode_png(
    py: Python<'_>,
    rgba: &[u8],
    width: u32,
    height: u32,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let png = decode::encode_png(&image(rgba, width, height)?)?;
        return crate::python::output(png, out.as_deref());
    })
}

/// The mipmap mode a texture's path or name calls for
#[pyfunction]
fn mipmap_mode_for_texture_name(name: PathBuf) -> MipmapMode {
    MipmapMode::for_texture_name(name)
}

/// A full RGBA8 mip chain, level 0 first, without the GIL
#[pyfunction]
#[pyo3(signature = (rgba, width, height, *, mipmap_mode = MipmapMode::Color))]
fn rgba8_mip_chain(
    py: Python<'_>,
    rgba: &[u8],
    width: u32,
    height: u32,
    mipmap_mode: MipmapMode,
) -> Result<Vec<Vec<u8>>, super::TextureError> {
    py.detach(|| Ok(mips::rgba8_chain(&image(rgba, width, height)?, mipmap_mode)))
}

/// A full ORM mip chain, level 0 first, without the GIL
#[pyfunction]
#[pyo3(signature = (
    rgba,
    width,
    height,
    *,
    normal_rgba = None,
    roughness_variance_scale = orm::DEFAULT_ROUGHNESS_VARIANCE_SCALE,
))]
fn orm_mip_chain(
    py: Python<'_>,
    rgba: &[u8],
    width: u32,
    height: u32,
    normal_rgba: Option<&[u8]>,
    roughness_variance_scale: f32,
) -> Result<Vec<Vec<u8>>, super::TextureError> {
    py.detach(|| {
        let normal = normal_rgba
            .map(|normal| image(normal, width, height))
            .transpose()?;
        orm::mip_chain(
            &image(rgba, width, height)?,
            normal.as_ref(),
            roughness_variance_scale,
        )
    })
}

/// An uncompressed RGBA8 KTX2 file holding the given levels unchanged, or
/// `None` once written to `out`, without the GIL
#[pyfunction(signature = (levels, width, height, *, out = None))]
fn encode_rgba8_ktx2(
    py: Python<'_>,
    levels: Vec<PyBackedBytes>,
    width: u32,
    height: u32,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let levels: Vec<Vec<u8>> = levels.iter().map(|level| level.to_vec()).collect();
        let file = ktx2::encode_rgba8(&levels, width, height)?;
        return crate::python::output(file, out.as_deref());
    })
}

/// An uncompressed RGBA8 KTX2 file of an image and its full mip chain, or
/// `None` once written to `out`, without the GIL
#[pyfunction]
#[pyo3(signature = (rgba, width, height, *, mipmap_mode = MipmapMode::Color, out = None))]
fn rgba8_ktx2(
    py: Python<'_>,
    rgba: &[u8],
    width: u32,
    height: u32,
    mipmap_mode: MipmapMode,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let file = ktx2::encode_rgba8_with_mips(&image(rgba, width, height)?, mipmap_mode)?;
        return crate::python::output(file, out.as_deref());
    })
}

/// The levels, width and height of an uncompressed RGBA8 KTX2 file, from
/// data or a file, or `None` for any other kind
#[pyfunction]
fn read_rgba8_ktx2_levels(
    py: Python<'_>,
    source: PySource,
) -> Result<Option<Levels>, super::TextureError> {
    py.detach(|| ktx2::read_rgba8(source.as_source()))
}

/// Check a buffer against its declared image size
fn checked_size(
    pixels: &[u8],
    width: usize,
    height: usize,
    channels: usize,
) -> Result<(), super::TextureError> {
    if width == 0
        || height == 0
        || width
            .checked_mul(height)
            .and_then(|n| n.checked_mul(channels))
            != Some(pixels.len())
    {
        return Err(super::TextureError::Invalid(format!(
            "a {width}x{height} image of {channels} channels does not fit {} bytes",
            pixels.len()
        )));
    }
    return Ok(());
}

/// Bilinearly resize an 8-bit gray image as Pillow does, without the GIL
#[pyfunction]
fn resize_gray8(
    py: Python<'_>,
    pixels: &[u8],
    width: usize,
    height: usize,
    new_width: usize,
    new_height: usize,
) -> Result<Vec<u8>, super::TextureError> {
    checked_size(pixels, width, height, 1)?;
    if new_width == 0 || new_height == 0 {
        return Err(super::TextureError::Invalid(
            "cannot resize to an empty image".to_owned(),
        ));
    }
    py.detach(|| {
        Ok(resample::resize_gray8(
            pixels,
            (width, height),
            (new_width, new_height),
            Filter::Bilinear,
        ))
    })
}

/// Bilinearly resize an 8-bit RGBA image as Pillow does, with premultiplied
/// alpha, without the GIL
#[pyfunction]
fn resize_rgba8(
    py: Python<'_>,
    pixels: &[u8],
    width: usize,
    height: usize,
    new_width: usize,
    new_height: usize,
) -> Result<Vec<u8>, super::TextureError> {
    checked_size(pixels, width, height, 4)?;
    if new_width == 0 || new_height == 0 {
        return Err(super::TextureError::Invalid(
            "cannot resize to an empty image".to_owned(),
        ));
    }
    py.detach(|| {
        Ok(resample::resize_rgba8(
            pixels,
            (width, height),
            (new_width, new_height),
            Filter::Bilinear,
        ))
    })
}

/// Roblox textures: decoding KTX and KTX2, and writing RGBA8 KTX2 files with
/// Roblox-style mip chains
#[pymodule(submodule, module = "libfleasion")]
pub mod texture {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{
        MipmapMode, decode_ktx, decode_texture_slot, encode_png, encode_rgba8_ktx2, ktx_to_png,
        mipmap_mode_for_texture_name, orm_mip_chain, read_rgba8_ktx2_levels, resize_gray8,
        resize_rgba8, rgba8_ktx2, rgba8_mip_chain, strip_ktx_prefix,
    };

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add("TextureError", py.get_type::<super::TextureError>())?;
        module.add("KTX1_MAGIC", crate::texture::ktx::KTX1_MAGIC.as_slice())?;
        module.add("KTX2_MAGIC", crate::texture::ktx::KTX2_MAGIC.as_slice())?;
        module.add(
            "RGBA8_MIPS_VERSION",
            crate::texture::ktx2::RGBA8_MIPS_VERSION,
        )?;
        module.add(
            "VK_FORMAT_R8G8B8A8_UNORM",
            crate::texture::ktx2::VK_FORMAT_R8G8B8A8_UNORM,
        )?;
        return Ok(());
    }
}
