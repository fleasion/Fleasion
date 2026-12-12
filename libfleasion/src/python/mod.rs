//! What every area's Python bindings share: the input Python passes, as
//! data or a path, and writing results where Python asks for them

pub(crate) mod enums;

use std::io;
use std::path::{Path, PathBuf};

use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::pybacked::{PyBackedBytes, PyBackedStr};
use pyo3::types::{PyByteArray, PyBytes, PyString};

use crate::source::{FileError, Source, TextSource};

/// A reader's binary input as Python passes it: `bytes` or `bytearray`
/// holding the data, or an `os.PathLike` naming a file. A `str` is refused,
/// so text is never taken for a path
pub(crate) enum PySource {
    Bytes(PyBackedBytes),
    Path(PathBuf),
}

impl PySource {
    /// The input as the Rust API takes it
    pub(crate) fn as_source(&self) -> Source<'_> {
        return match self {
            Self::Bytes(data) => Source::Bytes(data),
            Self::Path(path) => Source::Path(path),
        };
    }
}

impl<'a, 'py> FromPyObject<'a, 'py> for PySource {
    type Error = PyErr;

    fn extract(object: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        if object.is_instance_of::<PyBytes>() || object.is_instance_of::<PyByteArray>() {
            return Ok(Self::Bytes(object.extract()?));
        }
        if object.is_instance_of::<PyString>() {
            return Err(PyTypeError::new_err(
                "expected bytes or an os.PathLike such as pathlib.Path, not str",
            ));
        }
        return Ok(Self::Path(object.extract()?));
    }
}

/// A reader's text input as Python passes it: a `str` holding the text,
/// `bytes` or `bytearray` holding it encoded, or an `os.PathLike` naming a
/// file
pub(crate) enum PyTextSource {
    Text(PyBackedStr),
    Bytes(PyBackedBytes),
    Path(PathBuf),
}

impl PyTextSource {
    /// The input as the Rust API takes it
    pub(crate) fn as_source(&self) -> TextSource<'_> {
        return match self {
            Self::Text(text) => TextSource::Text(text),
            Self::Bytes(data) => TextSource::Bytes(data),
            Self::Path(path) => TextSource::Path(path),
        };
    }
}

impl<'a, 'py> FromPyObject<'a, 'py> for PyTextSource {
    type Error = PyErr;

    fn extract(object: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        if object.is_instance_of::<PyString>() {
            return Ok(Self::Text(object.extract()?));
        }
        if object.is_instance_of::<PyBytes>() || object.is_instance_of::<PyByteArray>() {
            return Ok(Self::Bytes(object.extract()?));
        }
        return Ok(Self::Path(object.extract()?));
    }
}

/// The value itself, or `None` once it is written to `out`, creating any
/// missing parent directories
pub(crate) fn output<T: AsRef<[u8]>>(value: T, out: Option<&Path>) -> PyResult<Option<T>> {
    let Some(out) = out else {
        return Ok(Some(value));
    };
    crate::source::write(out, value.as_ref())?;
    return Ok(None);
}

impl From<FileError> for PyErr {
    /// The `OSError` subclass Python raises for the failure, such as
    /// `FileNotFoundError`, with the path in its message
    fn from(error: FileError) -> Self {
        return PyErr::from(io::Error::new(error.kind, error.to_string()));
    }
}
