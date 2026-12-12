//! The Python side of meshes: forwarders that release the GIL, `MeshError`,
//! and the `libfleasion.mesh` module

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::{Bone, Influence, Mesh, Result, RiggedMesh, Vertex};

create_exception!(
    libfleasion.mesh,
    MeshError,
    PyValueError,
    "A mesh, a CSG mesh or an OBJ document is malformed."
);

impl From<super::MeshError> for PyErr {
    fn from(error: super::MeshError) -> Self {
        MeshError::new_err(error.to_string())
    }
}

#[pymethods]
impl Vertex {
    fn __repr__(&self) -> String {
        format!(
            "Vertex(position={:?}, normal={:?}, uv={:?}, color={}, tangent={})",
            self.position,
            self.normal,
            self.uv,
            bytes_repr(&self.color),
            bytes_repr(&self.tangent)
        )
    }
}

#[pymethods]
impl Mesh {
    /// The highest level of detail of a FileMesh, gzipped or not. Skinning
    /// and facial animation data are skipped, not validated
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, data: &[u8]) -> Result<Self> {
        py.detach(|| Self::read(data))
    }

    /// The geometry in OBJ text. Comments, groups, materials and other
    /// records this module has no use for are skipped
    #[staticmethod]
    #[pyo3(name = "from_obj")]
    fn py_from_obj(py: Python<'_>, text: &str) -> Result<Self> {
        py.detach(|| Self::from_obj(text))
    }

    /// The mesh as a FileMesh v2, with 40-byte vertices that keep their
    /// colors and tangent bytes
    #[pyo3(name = "to_v2")]
    fn py_to_v2(&self, py: Python<'_>) -> Result<Vec<u8>> {
        py.detach(|| self.to_v2())
    }

    /// The mesh as OBJ text, with vertex colors on the `v` records
    #[pyo3(name = "to_obj")]
    fn py_to_obj(&self, py: Python<'_>) -> String {
        py.detach(|| self.to_obj())
    }

    fn __repr__(&self) -> String {
        format!(
            "<Mesh with {} vertices and {} faces>",
            self.vertices.len(),
            self.faces.len()
        )
    }
}

#[pymethods]
impl Bone {
    fn __repr__(&self) -> String {
        format!(
            "Bone(name={:?}, parent={}, lod_parent={})",
            self.name,
            optional_index(self.parent),
            optional_index(self.lod_parent)
        )
    }
}

#[pymethods]
impl Influence {
    fn __repr__(&self) -> String {
        format!(
            "Influence(joints={:?}, weights={:?})",
            self.joints, self.weights
        )
    }
}

#[pymethods]
impl RiggedMesh {
    /// The skinned mesh in a FileMesh, gzipped or not, or `None` if it has
    /// no skeleton
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, data: &[u8]) -> Result<Option<Self>> {
        py.detach(|| Self::read(data))
    }

    fn __repr__(&self) -> String {
        format!(
            "<RiggedMesh {:?} with {} vertices and {} bones>",
            self.version,
            self.mesh.vertices.len(),
            self.bones.len()
        )
    }
}

/// An index as Python writes an `int | None`
fn optional_index(index: Option<usize>) -> String {
    return index.map_or_else(|| "None".to_owned(), |index| index.to_string());
}

/// A byte array as Python code that makes the `bytes` it becomes there
pub(crate) fn bytes_repr(bytes: &[u8]) -> String {
    return format!("bytes({bytes:?})");
}

/// Whether the data is a FileMesh of a version this module reads, gzipped or
/// not. Only checks the header
#[pyfunction]
fn is_mesh(py: Python<'_>, data: &[u8]) -> bool {
    py.detach(|| super::is_mesh(data))
}

/// The highest level of detail of a FileMesh, gzipped or not, as OBJ text
#[pyfunction]
fn to_obj(py: Python<'_>, data: &[u8]) -> Result<String> {
    py.detach(|| super::to_obj(data))
}

/// OBJ text as a FileMesh v2, keeping vertex colors
#[pyfunction]
fn from_obj(py: Python<'_>, text: &str) -> Result<Vec<u8>> {
    py.detach(|| super::from_obj(text))
}

/// Whether a FileMesh, gzipped or not, has a skeleton. Reads only the
/// skeleton, not the geometry
#[pyfunction]
fn is_rigged(py: Python<'_>, data: &[u8]) -> bool {
    py.detach(|| super::is_rigged(data))
}

/// A skinned mesh, gzipped or not, as a binary glTF 2.0 file. Fails if the
/// mesh has no skeleton or no faces
#[pyfunction]
fn export_glb(py: Python<'_>, data: &[u8]) -> Result<Vec<u8>> {
    py.detach(|| super::export_glb(data))
}

/// Roblox FileMesh: reading every version, writing v2, converting to and
/// from Wavefront OBJ, and exporting skinned meshes as binary glTF
#[pymodule(submodule, module = "libfleasion")]
pub mod mesh {
    #[pymodule_export]
    use super::{
        Bone, Influence, Mesh, RiggedMesh, Vertex, export_glb, from_obj, is_mesh, is_rigged, to_obj,
    };
    use pyo3::prelude::*;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("MeshError", module.py().get_type::<super::MeshError>())
    }
}
