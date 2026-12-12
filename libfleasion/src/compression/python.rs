//! The Python side of compression: the exception, GIL-free functions and
//! the `libfleasion.compression` module

use std::path::PathBuf;

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::{CompressionError, MAX_ASSET_SIZE, lz4};
use crate::python::PySource;

create_exception!(
    libfleasion.compression,
    DecompressionError,
    PyValueError,
    "Compressed data is malformed, or decompresses to the wrong size or past the limit."
);

impl From<CompressionError> for PyErr {
    fn from(error: CompressionError) -> Self {
        DecompressionError::new_err(error.to_string())
    }
}

/// Compress `data` into one LZ4 block, without a size prefix, without the GIL
#[pyfunction]
fn lz4_compress_block(py: Python<'_>, data: &[u8]) -> Vec<u8> {
    py.detach(|| lz4::compress_block(data))
}

/// Decompress an LZ4 block that must decompress to exactly
/// `uncompressed_size` bytes, without the GIL
#[pyfunction]
fn lz4_decompress_block(
    py: Python<'_>,
    block: &[u8],
    uncompressed_size: usize,
) -> Result<Vec<u8>, CompressionError> {
    py.detach(|| lz4::decompress_block(block, uncompressed_size))
}

/// Decompress an LZ4 block after its 4-byte little-endian size, refusing
/// more than `max_size` bytes, without the GIL
#[pyfunction]
#[pyo3(signature = (data, *, max_size))]
fn lz4_decompress_size_prepended(
    py: Python<'_>,
    data: &[u8],
    max_size: usize,
) -> Result<Vec<u8>, CompressionError> {
    py.detach(|| lz4::decompress_size_prepended(data, max_size))
}

/// The payload of an asset as Roblox delivers it, after any CDN metadata
/// header, Zstandard frame and gzip wrapper, or `None` once written to
/// `out`. Each decompression is bounded by `max_size`
#[pyfunction]
#[pyo3(signature = (source, *, max_size = MAX_ASSET_SIZE, out = None))]
fn unwrap(
    py: Python<'_>,
    source: PySource,
    max_size: usize,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let data = source.as_source().read()?;
        let payload = super::unwrap(&data, max_size)?.into_owned();
        return crate::python::output(payload, out.as_deref());
    })
}

/// The data after any CDN metadata header, still compressed if it was, or
/// `None` once written to `out`
#[pyfunction]
#[pyo3(signature = (source, *, out = None))]
fn strip_metadata(
    py: Python<'_>,
    source: PySource,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let data = source.as_source().read()?;
        let payload = super::strip_metadata(&data).to_vec();
        return crate::python::output(payload, out.as_deref());
    })
}

/// The compression Roblox assets arrive in: LZ4 blocks in RBXM chunks and
/// Firefox session files, and the CDN's metadata headers, Zstandard frames
/// and gzip wrappers
#[pymodule(submodule, module = "libfleasion")]
pub mod compression {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{
        lz4_compress_block, lz4_decompress_block, lz4_decompress_size_prepended, strip_metadata,
        unwrap,
    };

    #[pymodule_export]
    const MAX_ASSET_SIZE: usize = super::MAX_ASSET_SIZE;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add(
            "DecompressionError",
            py.get_type::<super::DecompressionError>(),
        )?;
        return Ok(());
    }
}
