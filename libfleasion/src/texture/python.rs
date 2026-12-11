//! The Python side of textures: the exception, conversions, GIL-free
//! functions over bytes and the `libfleasion.texture` module

use std::path::PathBuf;

use pyo3::create_exception;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::PyString;

use super::resample::{self, Filter};
use super::{Libktx, MipmapMode, RgbaImage, decode, ktx, ktx2, mips, orm};

create_exception!(
    libfleasion.texture,
    TextureError,
    PyValueError,
    "A texture is not KTX, is in a format nothing here decodes, or is malformed."
);

impl From<super::TextureError> for PyErr {
    fn from(error: super::TextureError) -> Self {
        TextureError::new_err(error.to_string())
    }
}

// A mipmap mode is its name in Python: 'color', 'linear' or 'normal'
impl<'a, 'py> FromPyObject<'a, 'py> for MipmapMode {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        let name: &str = obj.extract()?;
        return Ok(name.parse()?);
    }
}

impl<'py> IntoPyObject<'py> for MipmapMode {
    type Target = PyString;
    type Output = Bound<'py, PyString>;
    type Error = std::convert::Infallible;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        Ok(PyString::intern(py, self.name()))
    }
}

#[pymethods]
impl Libktx {
    /// Load libktx 4.x from a path Fleasion trusts, such as its bundled
    /// `ktx.dll`; loading runs the library's own code
    #[new]
    fn py_new(path: PathBuf) -> PyResult<Self> {
        // SAFETY: Fleasion only passes the libktx it bundles
        let loaded = unsafe { Self::load(&path) };
        return loaded.map_err(|error| {
            PyOSError::new_err(format!(
                "cannot load libktx from {}: {error}",
                path.display()
            ))
        });
    }

    fn __repr__(&self) -> &'static str {
        "Libktx()"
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

/// Decode a KTX or KTX2 texture's base level to RGBA, without the GIL
#[pyfunction]
#[pyo3(signature = (data, *, libktx = None))]
fn decode_ktx(
    py: Python<'_>,
    data: &[u8],
    libktx: Option<&Libktx>,
) -> Result<(Vec<u8>, u32, u32), super::TextureError> {
    py.detach(|| decode::decode_ktx(data, libktx).map(parts))
}

/// Decode a KTX or KTX2 texture's base level to a PNG, without the GIL
#[pyfunction]
#[pyo3(signature = (data, *, libktx = None))]
fn ktx_to_png(
    py: Python<'_>,
    data: &[u8],
    libktx: Option<&Libktx>,
) -> Result<Vec<u8>, super::TextureError> {
    py.detach(|| decode::ktx_to_png(data, libktx))
}

/// Decode a TexturePack slot texture to RGBA, or `None` when it is not KTX,
/// without the GIL
#[pyfunction]
#[pyo3(signature = (data, *, libktx = None))]
fn decode_texture_slot(
    py: Python<'_>,
    data: &[u8],
    libktx: Option<&Libktx>,
) -> Result<Option<(Vec<u8>, u32, u32)>, super::TextureError> {
    py.detach(|| decode::decode_texture_slot(data, libktx).map(|image| image.map(parts)))
}

/// Encode RGBA pixels as a PNG, without the GIL
#[pyfunction]
fn encode_png(
    py: Python<'_>,
    rgba: &[u8],
    width: u32,
    height: u32,
) -> Result<Vec<u8>, super::TextureError> {
    py.detach(|| decode::encode_png(&image(rgba, width, height)?))
}

/// The mipmap mode a texture's path or name calls for
#[pyfunction]
fn mipmap_mode_for_texture_name(name: &str) -> MipmapMode {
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

/// An uncompressed RGBA8 KTX2 file holding the given levels unchanged,
/// without the GIL
#[pyfunction]
fn encode_rgba8_ktx2(
    py: Python<'_>,
    levels: Vec<PyBackedBytes>,
    width: u32,
    height: u32,
) -> Result<Vec<u8>, super::TextureError> {
    py.detach(|| {
        let levels: Vec<Vec<u8>> = levels.iter().map(|level| level.to_vec()).collect();
        ktx2::encode_rgba8(&levels, width, height)
    })
}

/// The levels, width and height of an uncompressed RGBA8 KTX2 file, or
/// `None` for any other kind
#[pyfunction]
fn read_rgba8_ktx2_levels(py: Python<'_>, data: &[u8]) -> Option<(Vec<Vec<u8>>, u32, u32)> {
    py.detach(|| ktx2::read_rgba8(data))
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
        decode_ktx, decode_texture_slot, encode_png, encode_rgba8_ktx2, ktx_to_png,
        mipmap_mode_for_texture_name, orm_mip_chain, read_rgba8_ktx2_levels, resize_gray8,
        resize_rgba8, rgba8_mip_chain, strip_ktx_prefix,
    };

    #[pymodule_export]
    use crate::texture::Libktx;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add("TextureError", py.get_type::<super::TextureError>())?;
        module.add("KTX1_MAGIC", crate::texture::ktx::KTX1_MAGIC.as_slice())?;
        module.add("KTX2_MAGIC", crate::texture::ktx::KTX2_MAGIC.as_slice())?;
        return Ok(());
    }
}
