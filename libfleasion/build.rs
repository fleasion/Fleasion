//! With the `python` feature, `multiple-pymethods` makes PyO3 register methods
//! when the program starts, so `cargo test` binaries need libpython at run
//! time. This adds its folder to their library search path. maturin's
//! extension-module builds and builds without the feature are unaffected

fn main() {
    #[cfg(feature = "python")]
    pyo3_build_config::add_libpython_rpath_link_args();
}
