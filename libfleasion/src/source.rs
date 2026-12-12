//! Where a reader's input comes from: data already in memory, or a file the
//! reader opens itself
//!
//! ```
//! use std::path::Path;
//!
//! use libfleasion::source::Source;
//!
//! let data = b"<roblox>";
//! assert_eq!(&*Source::from(data).read()?, data);
//! assert!(Source::from(Path::new("missing.rbxm")).read().is_err());
//! # Ok::<(), libfleasion::source::FileError>(())
//! ```
//!
//! Every reader in this crate takes `impl Into<Source>`, or
//! `impl Into<TextSource>` where its input is text, so a caller passes bytes
//! or a path to the same function. A `&str` is always text, never a path.

use std::borrow::Cow;
use std::fmt;
use std::io::{self, Read as _};
use std::path::{Path, PathBuf};

/// A reader's binary input
#[derive(Clone, Copy, Debug)]
pub enum Source<'a> {
    /// The data itself
    Bytes(&'a [u8]),
    /// A file to read the data from
    Path(&'a Path),
}

impl<'a> Source<'a> {
    /// The data, read from the file if this is a path
    pub fn read(self) -> Result<Cow<'a, [u8]>, FileError> {
        return match self {
            Self::Bytes(data) => Ok(Cow::Borrowed(data)),
            Self::Path(path) => Ok(Cow::Owned(
                std::fs::read(path).map_err(|error| FileError::new(path, &error))?,
            )),
        };
    }

    /// At most the first `limit` bytes of the data, reading no more of a file
    pub fn read_prefix(self, limit: usize) -> Result<Cow<'a, [u8]>, FileError> {
        return match self {
            Self::Bytes(data) => Ok(Cow::Borrowed(&data[..data.len().min(limit)])),
            Self::Path(path) => {
                let read = || -> io::Result<Vec<u8>> {
                    let mut prefix = Vec::new();
                    let file = std::fs::File::open(path)?;
                    io::Read::take(file, limit as u64).read_to_end(&mut prefix)?;
                    return Ok(prefix);
                };
                Ok(Cow::Owned(
                    read().map_err(|error| FileError::new(path, &error))?,
                ))
            }
        };
    }
}

impl<'a> From<&'a [u8]> for Source<'a> {
    fn from(data: &'a [u8]) -> Self {
        return Self::Bytes(data);
    }
}

impl<'a, const N: usize> From<&'a [u8; N]> for Source<'a> {
    fn from(data: &'a [u8; N]) -> Self {
        return Self::Bytes(data);
    }
}

impl<'a> From<&'a Vec<u8>> for Source<'a> {
    fn from(data: &'a Vec<u8>) -> Self {
        return Self::Bytes(data);
    }
}

impl<'a> From<&'a Path> for Source<'a> {
    fn from(path: &'a Path) -> Self {
        return Self::Path(path);
    }
}

impl<'a> From<&'a PathBuf> for Source<'a> {
    fn from(path: &'a PathBuf) -> Self {
        return Self::Path(path);
    }
}

/// A reader's text input. Bytes and files are decoded as UTF-8 with invalid
/// sequences replaced, as OBJ files often carry stray bytes in comments and
/// names
#[derive(Clone, Copy, Debug)]
pub enum TextSource<'a> {
    /// The text itself
    Text(&'a str),
    /// The text's bytes
    Bytes(&'a [u8]),
    /// A file to read the text from
    Path(&'a Path),
}

impl<'a> TextSource<'a> {
    /// The text, decoded from the bytes or read from the file
    pub fn read(self) -> Result<Cow<'a, str>, FileError> {
        return match self {
            Self::Text(text) => Ok(Cow::Borrowed(text)),
            Self::Bytes(data) => Ok(String::from_utf8_lossy(data)),
            Self::Path(path) => {
                let data = std::fs::read(path).map_err(|error| FileError::new(path, &error))?;
                Ok(match String::from_utf8(data) {
                    Ok(text) => Cow::Owned(text),
                    Err(error) => {
                        Cow::Owned(String::from_utf8_lossy(error.as_bytes()).into_owned())
                    }
                })
            }
        };
    }
}

impl<'a> From<&'a [u8]> for TextSource<'a> {
    fn from(data: &'a [u8]) -> Self {
        return Self::Bytes(data);
    }
}

impl<'a> From<&'a Vec<u8>> for TextSource<'a> {
    fn from(data: &'a Vec<u8>) -> Self {
        return Self::Bytes(data);
    }
}

impl<'a> From<&'a str> for TextSource<'a> {
    fn from(text: &'a str) -> Self {
        return Self::Text(text);
    }
}

impl<'a> From<&'a String> for TextSource<'a> {
    fn from(text: &'a String) -> Self {
        return Self::Text(text);
    }
}

impl<'a> From<&'a Path> for TextSource<'a> {
    fn from(path: &'a Path) -> Self {
        return Self::Path(path);
    }
}

impl<'a> From<&'a PathBuf> for TextSource<'a> {
    fn from(path: &'a PathBuf) -> Self {
        return Self::Path(path);
    }
}

/// Writes data to a file, creating any missing parent directories first
pub fn write(path: &Path, data: &[u8]) -> Result<(), FileError> {
    if let Some(parent) = path.parent()
        && !parent.as_os_str().is_empty()
    {
        std::fs::create_dir_all(parent).map_err(|error| FileError::new(parent, &error))?;
    }
    return std::fs::write(path, data).map_err(|error| FileError::new(path, &error));
}

/// A file that could not be read or written. Raised in Python as the
/// matching `OSError` subclass, such as `FileNotFoundError`
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FileError {
    /// The file or directory the failure is about
    pub path: PathBuf,
    /// What kind of failure it was
    pub kind: io::ErrorKind,
    /// The operating system's description of the failure
    pub message: String,
}

impl FileError {
    pub(crate) fn new(path: &Path, error: &io::Error) -> Self {
        return Self {
            path: path.to_path_buf(),
            kind: error.kind(),
            message: error.to_string(),
        };
    }
}

impl fmt::Display for FileError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.path.display(), self.message)
    }
}

impl std::error::Error for FileError {}
