//! The Python side of asset kinds: the `AssetKind` enum's properties, the
//! GIL-free `classify`, and the `libfleasion.asset` module

use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;

use super::AssetKind;
use crate::python::PySource;
use crate::python::enums::{EnumClass, PyEnum, add_property, py_enum};

impl PyEnum for AssetKind {
    const NAME: &'static str = "AssetKind";
    const MODULE: &'static str = "libfleasion.asset";
    const DOC: &'static str = "The kinds of asset Fleasion meets, as their bytes show them. The value is the name in lowercase.";
    const VARIANTS: &'static [Self] = &Self::ALL;

    /// The kind's name, in lowercase
    fn value(self) -> &'static str {
        self.name()
    }

    fn extend_class(namespace: &Bound<'_, PyAny>) -> PyResult<()> {
        add_property(
            namespace,
            "extension",
            "The usual file extension for the kind, with its dot, such as `.png`, or `.bin` for an unknown kind.",
            Self::extension,
        )?;
        add_property(
            namespace,
            "is_image",
            "Whether the kind is an image: a picture format or a KTX texture.",
            Self::is_image,
        )?;
        add_property(
            namespace,
            "is_texture",
            "Whether the kind is a KTX or KTX2 texture.",
            Self::is_texture,
        )?;
        add_property(
            namespace,
            "is_audio",
            "Whether the kind is audio.",
            Self::is_audio,
        )?;
        add_property(
            namespace,
            "is_font",
            "Whether the kind is a font.",
            Self::is_font,
        )?;
        add_property(
            namespace,
            "is_document",
            "Whether the kind is a Roblox document: a model or place, binary or XML.",
            Self::is_document,
        )?;
        return add_property(
            namespace,
            "is_place",
            "Whether the kind is a Roblox place, binary or XML.",
            Self::is_place,
        );
    }

    fn class_cell() -> &'static PyOnceLock<EnumClass> {
        static CLASS: PyOnceLock<EnumClass> = PyOnceLock::new();
        &CLASS
    }
}

py_enum!(AssetKind);

/// The kind of an asset, from the start of the data or of a file, without
/// the GIL. With `unwrap`, the payload's kind after any CDN metadata header
/// and Zstandard or gzip wrapper; without, the bytes' own kind
#[pyfunction]
#[pyo3(signature = (source, *, unwrap = true))]
fn classify(py: Python<'_>, source: PySource, unwrap: bool) -> AssetKind {
    py.detach(|| {
        if unwrap {
            return super::classify(source.as_source());
        }
        let Ok(data) = source.as_source().read_prefix(super::PAYLOAD_PREFIX_SIZE) else {
            return AssetKind::Unknown;
        };
        return super::sniff(&data);
    })
}

/// What kind of asset some data is, from the magic numbers and structure at
/// its start
#[pymodule(submodule, module = "libfleasion")]
pub mod asset {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::classify;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        crate::python::enums::add::<super::AssetKind>(module)
    }
}
