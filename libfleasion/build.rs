//! With `multiple-pymethods`, PyO3 registers methods when the program starts,
//! so `cargo test` binaries need libpython at run time. This adds its folder to
//! their library search path. maturin's extension-module builds are unaffected

fn main() {
    pyo3_build_config::add_libpython_rpath_link_args();
}
