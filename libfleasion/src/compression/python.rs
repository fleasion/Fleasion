//! The Python side of compression: the exception, GIL-free LZ4 functions and
//! the `libfleasion.compression` module

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::{CompressionError, lz4};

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

/// The compression Roblox assets arrive in. LZ4 blocks for now, as RBXM
/// chunks and Firefox session files store them
#[pymodule(submodule, module = "libfleasion")]
pub mod compression {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{lz4_compress_block, lz4_decompress_block, lz4_decompress_size_prepended};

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
