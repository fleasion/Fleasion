//! Roblox FileMesh: reading every version from the v1 text format to the
//! chunked v7 layout with Draco geometry, writing v2, converting to and from
//! Wavefront OBJ, and exporting skinned meshes as binary glTF
//!
//! ```
//! use libfleasion::mesh::{self, Mesh};
//!
//! let v2 = mesh::from_obj("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")?;
//! assert_eq!(Mesh::read(&v2)?.faces, [[0, 1, 2]]);
//! # Ok::<(), libfleasion::mesh::MeshError>(())
//! ```
//!
//! With the `python` feature, this is also `libfleasion.mesh`.

mod decode;
mod glb;
mod obj;
#[cfg(feature = "python")]
pub(crate) mod python;
mod rig;
#[cfg(test)]
mod tests;

use std::borrow::Cow;
use std::fmt;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use crate::compression::{CompressionError, gzip};

pub use glb::export_glb;
pub(crate) use obj::write_obj;
pub use rig::{Bone, Influence, RiggedMesh, is_rigged};

pub(crate) use MeshError::Invalid;
pub(crate) type Result<T> = std::result::Result<T, MeshError>;

/// The most bytes a decompressed mesh, or any table inside one, may take.
/// Bounds the memory a hostile header can make a decoder allocate
const MAX_SIZE: usize = 256 << 20;

/// Why a mesh, a CSG mesh or an OBJ document could not be read or written.
/// Raised in Python as `libfleasion.mesh.MeshError`, a `ValueError`
#[derive(Debug)]
pub enum MeshError {
    /// A field is malformed, or one table references past the end of another
    Invalid(&'static str),
    /// The gzip wrapper is corrupt or decompresses past [`MAX_SIZE`]
    Gzip(CompressionError),
    /// The Draco stream inside a v7 COREMESH chunk failed to decode
    Draco(draco_core::DracoError),
    /// The OBJ document has a malformed record on this one-based line
    Obj(usize),
}

impl fmt::Display for MeshError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Invalid(message) => f.write_str(message),
            Self::Gzip(error) => write!(f, "invalid gzip wrapper: {error}"),
            Self::Draco(error) => write!(f, "Draco decode failed: {error}"),
            Self::Obj(line) => write!(f, "invalid OBJ data on line {line}"),
        }
    }
}

impl std::error::Error for MeshError {}

/// One mesh vertex, with its texture coordinates in OBJ orientation
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.mesh", frozen, eq, get_all)
)]
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Vertex {
    /// Position in model space
    pub position: [f64; 3],
    /// Surface normal in model space
    pub normal: [f64; 3],
    /// Texture coordinates with V pointing up. The third component is only
    /// nonzero in v1 meshes, which store one
    pub uv: [f64; 3],
    /// Red, green, blue and alpha, opaque white when the file has no colors
    pub color: [u8; 4],
    /// The packed tangent bytes of a fixed-layout vertex, kept so writing the
    /// vertex back out preserves them
    pub tangent: [u8; 4],
}

/// The highest level of detail of a mesh, as vertices and zero-based
/// triangles indexing them
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.mesh", frozen, get_all)
)]
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Mesh {
    /// Vertices in file order
    pub vertices: Vec<Vertex>,
    /// Triangles as three indices into `vertices`
    pub faces: Vec<[u32; 3]>,
}

/// Whether the data is a FileMesh of a version this module reads, gzipped or
/// not. Only checks the header
pub fn is_mesh(data: &[u8]) -> bool {
    return unwrap_mesh(data).is_ok_and(|bytes| version(&bytes).is_some());
}

/// The highest level of detail of a FileMesh, gzipped or not, as OBJ text
pub fn to_obj(data: &[u8]) -> Result<String> {
    let data = unwrap_mesh(data)?;
    let (version, body) = decode::split(&data)?;
    let mesh = decode::geometry(version, body)?;

    // Only v1 meshes have a third texture coordinate worth keeping
    return Ok(mesh.obj(version.starts_with("version 1.")));
}

/// OBJ text as a FileMesh v2, keeping vertex colors
pub fn from_obj(text: &str) -> Result<Vec<u8>> {
    return Mesh::from_obj(text)?.to_v2();
}

/// The data itself, or its decompressed contents if it is gzipped
fn unwrap_mesh(data: &[u8]) -> Result<Cow<'_, [u8]>> {
    return gzip::decompress_if_gzip(data, MAX_SIZE).map_err(MeshError::Gzip);
}

/// The twelve-byte version line at the start of the data, if it names a
/// version this module reads
fn version(data: &[u8]) -> Option<&str> {
    let header = std::str::from_utf8(data.get(..12)?).ok()?;
    return match header {
        "version 2.00" | "version 3.00" | "version 3.01" | "version 4.00" | "version 4.01"
        | "version 5.00" | "version 6.00" | "version 7.00" => Some(header),
        _ if header.starts_with("version 1.") => Some(header),
        _ => None,
    };
}

/// A cursor over little-endian binary records, shared by the FileMesh and
/// CSGMDL readers. Every read fails instead of running past the end
#[derive(Clone, Copy)]
pub(crate) struct Reader<'a>(pub &'a [u8]);

impl<'a> Reader<'a> {
    /// The next `size` bytes, or an error that leaves the cursor in place
    pub fn take(&mut self, size: usize) -> Result<&'a [u8]> {
        let (value, rest) = self
            .0
            .split_at_checked(size)
            .ok_or(Invalid("truncated mesh data"))?;
        self.0 = rest;
        return Ok(value);
    }

    /// The bytes of a table of `count` records of `stride` bytes each. Checks
    /// the whole table fits before a caller allocates room for its records
    pub fn records(&mut self, count: usize, stride: usize) -> Result<&'a [u8]> {
        let size = count
            .checked_mul(stride)
            .ok_or(Invalid("mesh table too large"))?;
        return self.take(size);
    }

    /// The next `N` bytes as an array
    pub fn bytes<const N: usize>(&mut self) -> Result<[u8; N]> {
        return self
            .take(N)?
            .try_into()
            .map_err(|_| Invalid("truncated mesh field"));
    }

    /// The next little-endian `u16`
    pub fn u16(&mut self) -> Result<u16> {
        return Ok(u16::from_le_bytes(self.bytes()?));
    }

    /// The next little-endian `u32`
    pub fn u32(&mut self) -> Result<u32> {
        return Ok(u32::from_le_bytes(self.bytes()?));
    }

    /// A `u32` record count, widened for indexing
    pub fn count(&mut self) -> Result<usize> {
        return Ok(self.u32()? as usize);
    }

    /// The next `N` single-precision floats, widened to double precision
    pub fn floats<const N: usize>(&mut self) -> Result<[f64; N]> {
        let mut values = [0.; N];
        for value in &mut values {
            *value = f64::from(f32::from_le_bytes(self.bytes()?));
        }
        return Ok(values);
    }

    /// Fails if any bytes are left, for layouts with an exact size
    pub fn finish(self) -> Result<()> {
        if !self.0.is_empty() {
            return Err(Invalid("unexpected trailing mesh data"));
        }
        return Ok(());
    }
}
