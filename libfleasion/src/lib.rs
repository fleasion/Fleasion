//! Fleasion's native core, imported from Python as `libfleasion`
//!
//! Each area is a module, such as [`spring`]. Its `mod.rs` holds the logic and
//! the API that Rust and Python share, its `python.rs` holds the Python-only
//! methods and any wrapper classes, and its `tests.rs` holds the Rust tests.
//!
//! Every class is merged by default: the Rust type is the Python class. A type
//! with lifetimes, generic parameters or borrowed data instead gets an owning
//! `Py<Name>` wrapper in its area's `python.rs`.
//!
//! All classes live in the one compiled module below, `libfleasion._native`,
//! and each area re-exports its own from `python/libfleasion/<area>.py`. The
//! full conventions are in `AGENTS.md`.

pub mod spring;

/// Fleasion's native core. Import from the area modules, such as
/// `libfleasion.spring`, rather than from here
#[pyo3::pymodule]
mod _native {
    #[pymodule_export]
    use crate::spring::{Spring, SpringState, SpringTuning};

    #[pymodule_export]
    const DEFAULT_PRECISION: f64 = crate::spring::Precision::DEFAULT.get();

    #[pymodule_export]
    const UNIT_PRECISION: f64 = crate::spring::Precision::UNIT.get();
}
