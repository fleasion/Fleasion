//! The Python side of textures: the exception, conversions, GIL-free
//! functions over bytes and the `libfleasion.texture` module

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::sync::PyOnceLock;
use pyo3::types::PyMapping;
use std::path::PathBuf;

use std::collections::BTreeMap;

use super::{
    Ktx2Info, MipChain, MipmapMode, RgbaImage, TextureMap, TexturePack, TexturePackEntry, decode,
    image, ktx, orm,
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

/// The KTX or KTX2 data after any short wrapper before its magic
#[pyfunction]
fn strip_ktx_prefix(data: &[u8]) -> Option<&[u8]> {
    ktx::strip_prefix(data)
}

/// Decode a KTX or KTX2 texture's base level to a PNG, or `None` once
/// written to `out`, without the GIL
#[pyfunction(signature = (source, *, out = None))]
fn ktx_to_png(py: Python<'_>, source: PySource, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(decode::ktx_to_png(source.as_source())?, out.as_deref()))
}

/// Decode an image to RGBA, from data or a file, without the GIL
///
/// The data may be wrapped as Roblox delivers it. KTX and KTX2 textures
/// decode their base level, and anything else is read as PNG, JPEG, GIF,
/// WebP, BMP or TGA.
#[pyfunction]
fn decode_image(py: Python<'_>, source: PySource) -> Result<RgbaImage, super::TextureError> {
    py.detach(|| image::decode_image(source.as_source()))
}

/// An image as a PNG file, or `None` once written to `out`, from data or a
/// file of anything `decode_image` reads, without the GIL. A PNG is
/// returned as it is, unwrapped but not re-encoded
#[pyfunction(signature = (source, *, out = None))]
fn image_to_png(
    py: Python<'_>,
    source: PySource,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(image::image_to_png(source.as_source())?, out.as_deref()))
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

#[pymethods]
impl RgbaImage {
    /// An image from its pixels, which must be exactly `width * height * 4`
    /// bytes, with neither side zero
    #[new]
    fn py_new(width: u32, height: u32, pixels: &[u8]) -> Result<Self, super::TextureError> {
        Self::new(width, height, pixels.to_vec())
    }

    #[getter]
    fn get_width(&self) -> u32 {
        self.width()
    }

    #[getter]
    fn get_height(&self) -> u32 {
        self.height()
    }

    /// The pixels, row by row from the top
    #[getter]
    fn get_pixels(&self) -> &[u8] {
        self.pixels()
    }

    /// This image resized bilinearly to `width` by `height`, as Pillow
    /// resizes a mode `RGBA` image, with premultiplied alpha, without the GIL
    #[pyo3(name = "resize")]
    fn py_resize(
        &self,
        py: Python<'_>,
        width: u32,
        height: u32,
    ) -> Result<Self, super::TextureError> {
        py.detach(|| self.resize(width, height))
    }

    /// The full mip chain, level 0 first, filtered with `mipmap_mode`,
    /// without the GIL
    #[pyo3(name = "mip_chain", signature = (*, mipmap_mode = MipmapMode::Color))]
    fn py_mip_chain(&self, py: Python<'_>, mipmap_mode: MipmapMode) -> MipChain {
        py.detach(|| self.mip_chain(mipmap_mode))
    }

    /// The full mip chain of this image as a packed ORM texture, level 0
    /// first, without the GIL. A `normal` map of the same size broadens the
    /// roughness mips by `roughness_variance_scale` times its variance
    #[pyo3(name = "orm_mip_chain", signature = (
        *,
        normal = None,
        roughness_variance_scale = orm::DEFAULT_ROUGHNESS_VARIANCE_SCALE,
    ))]
    fn py_orm_mip_chain(
        &self,
        py: Python<'_>,
        normal: Option<PyRef<'_, Self>>,
        roughness_variance_scale: f32,
    ) -> Result<MipChain, super::TextureError> {
        let normal = normal.as_deref();
        py.detach(|| self.orm_mip_chain(normal, roughness_variance_scale))
    }

    /// The image as a PNG, or `None` once written to `out`, without the GIL
    #[pyo3(name = "to_png", signature = (*, out = None))]
    fn py_to_png(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(self.to_png()?, out.as_deref()))
    }

    /// An uncompressed RGBA8 KTX2 file of the image and its full mip chain,
    /// filtered with `mipmap_mode`, or `None` once written to `out`, without
    /// the GIL
    #[pyo3(name = "to_ktx2", signature = (*, mipmap_mode = MipmapMode::Color, out = None))]
    fn py_to_ktx2(
        &self,
        py: Python<'_>,
        mipmap_mode: MipmapMode,
        out: Option<PathBuf>,
    ) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(self.to_ktx2(mipmap_mode), out.as_deref()))
    }

    fn __getnewargs__(&self) -> (u32, u32, &[u8]) {
        (self.width(), self.height(), self.pixels())
    }

    fn __repr__(&self) -> String {
        format!("<RgbaImage {}x{}>", self.width(), self.height())
    }
}

#[pymethods]
impl MipChain {
    /// A chain from its levels, level 0 first. Each level must be the exact
    /// RGBA8 size of its mip, there must be at least one, and there may be
    /// no more than a full chain has
    #[new]
    fn py_new(
        width: u32,
        height: u32,
        levels: Vec<PyBackedBytes>,
    ) -> Result<Self, super::TextureError> {
        Self::new(
            width,
            height,
            levels.iter().map(|level| level.to_vec()).collect(),
        )
    }

    /// The levels of an uncompressed RGBA8 KTX2 file, from data or a file,
    /// or `None` for any other kind of file, without the GIL
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, source: PySource) -> Result<Option<Self>, super::TextureError> {
        py.detach(|| Self::read(source.as_source()))
    }

    /// The width of level 0
    #[getter]
    fn get_width(&self) -> u32 {
        self.width()
    }

    /// The height of level 0
    #[getter]
    fn get_height(&self) -> u32 {
        self.height()
    }

    /// The levels, level 0 first
    #[getter]
    fn get_levels(&self) -> Vec<&[u8]> {
        self.levels().iter().map(Vec::as_slice).collect()
    }

    /// Level 0 as an image
    #[pyo3(name = "base")]
    fn py_base(&self) -> RgbaImage {
        self.base()
    }

    /// An uncompressed RGBA8 KTX2 file holding these levels unchanged, or
    /// `None` once written to `out`, without the GIL
    #[pyo3(name = "to_ktx2", signature = (*, out = None))]
    fn py_to_ktx2(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(self.to_ktx2(), out.as_deref()))
    }

    fn __getnewargs__(&self) -> (u32, u32, Vec<&[u8]>) {
        (self.width(), self.height(), self.get_levels())
    }

    fn __repr__(&self) -> String {
        format!(
            "<MipChain {}x{}, {} levels>",
            self.width(),
            self.height(),
            self.levels().len()
        )
    }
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
        Ktx2Info, MipChain, RgbaImage, TexturePack, TexturePackEntry, composite_orm, decode_image,
        image_to_ktx2, image_to_png, ktx_to_png, mipmap_mode_for_texture_name, strip_ktx_prefix,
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
