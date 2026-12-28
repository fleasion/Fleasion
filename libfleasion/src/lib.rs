//! Fleasion's native core, a plain Rust library that is also imported from
//! Python as `libfleasion`
//!
//! Each area is a module, such as [`spring`]. Its `mod.rs` holds the logic and
//! the API that Rust and Python share, its `python.rs` holds the Python
//! bindings, any wrapper classes and the area's Python module, and its
//! `tests.rs` holds the Rust tests.
//!
//! The bindings are behind the `python` feature, which is off by default, so
//! Rust code can use the crate without PyO3 or libpython. With it, every class
//! is merged by default: the Rust type is the Python class. A type with
//! lifetimes, generic parameters or borrowed data instead gets an owning
//! `Py<Name>` wrapper in its area's `python.rs`.
//!
//! Every area's Python module, such as `libfleasion.spring`, is built into the
//! one compiled module below, `libfleasion._native`. Importing the area's file
//! in `python/libfleasion/` calls `_native.adopt`, which swaps that file's
//! module for the compiled one. The full conventions are in `AGENTS.md`.

pub mod animation;
pub mod asset;
pub mod compression;
pub mod csg;
pub mod keyscan;
pub mod mesh;
pub mod proxy;
pub mod rbx;
pub mod source;
pub mod spring;
pub mod texture;
pub mod tls;
pub mod transform;

#[cfg(feature = "python")]
mod python;

/// mimalloc, which reads documents faster than the system's allocator, with
/// the `mimalloc` feature
#[cfg(feature = "mimalloc")]
#[global_allocator]
static ALLOCATOR: mimalloc::MiMalloc = mimalloc::MiMalloc;

/// Fleasion's native core. Import from the area modules, such as
/// `libfleasion.spring`, rather than from here
#[cfg(feature = "python")]
#[pyo3::pymodule]
mod _native {
    use pyo3::exceptions::PyImportError;
    use pyo3::prelude::*;
    use pyo3::types::PyModule;

    #[pymodule_export]
    use crate::animation::python::animation;

    #[pymodule_export]
    use crate::asset::python::asset;

    #[pymodule_export]
    use crate::compression::python::compression;

    #[pymodule_export]
    use crate::csg::python::csg;

    #[pymodule_export]
    use crate::keyscan::python::keyscan;

    #[pymodule_export]
    use crate::mesh::python::mesh;

    #[pymodule_export]
    use crate::proxy::python::proxy;

    #[pymodule_export]
    use crate::rbx::python::rbx;

    #[pymodule_export]
    use crate::spring::python::spring;

    #[pymodule_export]
    use crate::texture::python::texture;

    #[pymodule_export]
    use crate::tls::python::tls;

    /// Put the area built here in place of the module `name` that is being
    /// imported, which importlib then returns instead
    #[pyfunction(pass_module)]
    fn adopt(module: &Bound<'_, PyModule>, name: &str) -> PyResult<()> {
        // Each area is an attribute named after the last part of its full name
        let attribute = name.rsplit_once('.').map_or(name, |(_, last)| last);
        let area = module
            .getattr(attribute)
            .ok()
            .and_then(|area| area.cast_into::<PyModule>().ok())
            .filter(|area| area.name().is_ok_and(|area_name| area_name == name))
            .ok_or_else(|| PyImportError::new_err(format!("libfleasion has no area {name}")))?;

        // importlib reads sys.modules again once the file has run
        let modules = module.py().import("sys")?.getattr("modules")?;
        modules.set_item(name, area)?;
        return Ok(());
    }
}
