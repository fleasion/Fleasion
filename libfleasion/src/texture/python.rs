//! The Python side of textures: the exception, conversions, GIL-free
//! functions over bytes and the `libfleasion.texture` module

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::sync::PyOnceLock;
use pyo3::types::PyMapping;
use std::path::PathBuf;

use super::ktx2::Levels;
use super::resample::{self, Filter};
use std::collections::BTreeMap;

use super::{
    Ktx2Info, MipmapMode, RgbaImage, TextureMap, TexturePack, TexturePackEntry, decode, image, ktx,
    ktx2, mips, orm,
};
use crate::python::PySource;
use crate::python::enums::{EnumClass, PyEnum, add_property, add_static_method, py_enum};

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

impl PyEnum for MipmapMode {
    const NAME: &'static str = "MipmapMode";
    const MODULE: &'static str = "libfleasion.texture";
    const DOC: &'static str =
        "How a texture's mips are filtered. The value is the mode's name in lowercase.";
    const VARIANTS: &'static [Self] = &Self::ALL;

    /// The mode's name: `color`, `linear` or `normal`
    fn value(self) -> &'static str {
        self.name()
    }

    fn class_cell() -> &'static PyOnceLock<EnumClass> {
        static CLASS: PyOnceLock<EnumClass> = PyOnceLock::new();
        &CLASS
    }
}

py_enum!(MipmapMode);

/// An image as Python passes it: tightly packed RGBA bytes and their size
fn rgba_image(pixels: &[u8], width: u32, height: u32) -> Result<RgbaImage, super::TextureError> {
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
        let png = decode::encode_png(&rgba_image(rgba, width, height)?)?;
        return crate::python::output(png, out.as_deref());
    })
}

/// Decode an image to RGBA, from data or a file, without the GIL
///
/// The data may be wrapped as Roblox delivers it. KTX and KTX2 textures
/// decode their base level, and anything else is read as PNG, JPEG, GIF,
/// WebP, BMP or TGA.
#[pyfunction]
fn decode_image(
    py: Python<'_>,
    source: PySource,
) -> Result<(Vec<u8>, u32, u32), super::TextureError> {
    py.detach(|| image::decode_image(source.as_source()).map(parts))
}

/// An uncompressed RGBA8 KTX2 file of an image and its full mip chain,
/// filtered with `mipmap_mode`, or `None` once written to `out`, from data
/// or a file of anything `decode_image` reads, without the GIL
#[pyfunction]
#[pyo3(signature = (source, *, mipmap_mode = MipmapMode::Color, out = None))]
fn image_to_ktx2(
    py: Python<'_>,
    source: PySource,
    mipmap_mode: MipmapMode,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let file = image::image_to_ktx2(source.as_source(), mipmap_mode)?;
        return crate::python::output(file, out.as_deref());
    })
}

/// An uncompressed RGBA8 KTX2 file of a packed ORM texture with its mip
/// chain, or `None` once written to `out`, without the GIL
///
/// Starts from `baseline`, the captured ORM slot, or from a 512 by 512
/// default when there is none or it does not decode. Each map in `maps`
/// replaces its channel with its image's red channel, resized to fit, or,
/// for `None`, clears it. `normal` drives the roughness mips' normal
/// variance; one that does not decode is ignored.
#[pyfunction]
#[pyo3(signature = (maps, *, baseline = None, normal = None, out = None))]
fn composite_orm(
    py: Python<'_>,
    maps: &Bound<'_, PyMapping>,
    baseline: Option<PySource>,
    normal: Option<PySource>,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    let maps = maps
        .items()?
        .iter()
        .map(|item| item.extract::<(TextureMap, Option<PySource>)>())
        .collect::<PyResult<BTreeMap<_, _>>>()?;
    py.detach(|| {
        let maps: Vec<_> = maps
            .iter()
            .map(|(map, source)| (*map, source.as_ref().map(PySource::as_source)))
            .collect();
        let file = image::composite_orm(
            baseline.as_ref().map(PySource::as_source),
            &maps,
            normal.as_ref().map(PySource::as_source),
        )?;
        return crate::python::output(file, out.as_deref());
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
    py.detach(|| {
        Ok(mips::rgba8_chain(
            &rgba_image(rgba, width, height)?,
            mipmap_mode,
        ))
    })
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
            .map(|normal| rgba_image(normal, width, height))
            .transpose()?;
        orm::mip_chain(
            &rgba_image(rgba, width, height)?,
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
        let file = ktx2::encode_rgba8_with_mips(&rgba_image(rgba, width, height)?, mipmap_mode)?;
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

impl PyEnum for TextureMap {
    const NAME: &'static str = "TextureMap";
    const MODULE: &'static str = "libfleasion.texture";
    const DOC: &'static str = "A map of a TexturePack, listed by Fleasion's fixed global index: the number replacement IDs such as ``123:3`` use. The value is its name in lowercase, as TexturePack XML spells it.";
    const VARIANTS: &'static [Self] = &Self::ALL;

    /// The map's name, in lowercase as TexturePack XML spells it
    fn value(self) -> &'static str {
        self.name()
    }

    fn extend_class(namespace: &Bound<'_, PyAny>) -> PyResult<()> {
        add_property(namespace, "index", "The map's global index.", Self::index)?;
        add_property(
            namespace,
            "orm_channel",
            "The channel of the packed ORM texture the map is stored in: 0 to 3 for red, green, blue and alpha, or None for the color and normal maps, which are textures of their own.",
            Self::orm_channel,
        )?;
        return add_static_method(
            namespace,
            "from_index",
            "The map with a global index, or None.",
            Self::from_index,
        );
    }

    fn class_cell() -> &'static PyOnceLock<EnumClass> {
        static CLASS: PyOnceLock<EnumClass> = PyOnceLock::new();
        &CLASS
    }
}

py_enum!(TextureMap);

#[pymethods]
impl TexturePack {
    /// Read a TexturePack, as Roblox delivers it, from data or a file,
    /// without the GIL
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, source: PySource) -> Result<Self, super::TextureError> {
        py.detach(|| Self::read(source.as_source()))
    }

    fn __repr__(&self) -> String {
        format!(
            "<TexturePack v{} with {} maps>",
            self.version
                .map_or_else(|| "?".to_owned(), |version| version.to_string()),
            self.entries.len()
        )
    }
}

#[pymethods]
impl TexturePackEntry {
    fn __repr__(&self) -> String {
        format!(
            "TexturePackEntry(tag={:?}, map={}, asset_id={}, slot={})",
            self.tag,
            self.map.name(),
            self.asset_id
                .map_or_else(|| "None".to_owned(), |id| id.to_string()),
            self.slot
        )
    }
}

#[pymethods]
impl Ktx2Info {
    /// Read the header of a KTX2 file, as Roblox delivers it, from data or a
    /// file, without the GIL. Fails if it is not KTX2
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, source: PySource) -> Result<Self, super::TextureError> {
        py.detach(|| Self::read(source.as_source()))
    }

    fn __repr__(&self) -> String {
        format!(
            "<Ktx2Info {}x{}, {} levels, format {}>",
            self.width, self.height, self.level_count, self.vk_format
        )
    }
}

/// Roblox textures: decoding KTX, KTX2 and ordinary images, and writing RGBA8
/// KTX2 files with Roblox-style mip chains
#[pymodule(submodule, module = "libfleasion")]
pub mod texture {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{
        Ktx2Info, TexturePack, TexturePackEntry, composite_orm, decode_image, decode_ktx,
        decode_texture_slot, encode_png, encode_rgba8_ktx2, image_to_ktx2, ktx_to_png,
        mipmap_mode_for_texture_name, orm_mip_chain, read_rgba8_ktx2_levels, resize_gray8,
        resize_rgba8, rgba8_ktx2, rgba8_mip_chain, strip_ktx_prefix,
    };

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add("TextureError", py.get_type::<super::TextureError>())?;
        crate::python::enums::add::<crate::texture::MipmapMode>(module)?;
        crate::python::enums::add::<crate::texture::TextureMap>(module)?;
        module.add("DEFAULT_ORM_SIZE", crate::texture::image::DEFAULT_ORM_SIZE)?;
        module.add("KTX1_MAGIC", crate::texture::ktx::KTX1_MAGIC.as_slice())?;
        module.add("KTX2_MAGIC", crate::texture::ktx::KTX2_MAGIC.as_slice())?;
        module.add("ORM_MIPS_VERSION", crate::texture::orm::ORM_MIPS_VERSION)?;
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
