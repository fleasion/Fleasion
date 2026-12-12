//! The Python side of meshes: forwarders that release the GIL, `MeshError`,
//! and the `libfleasion.mesh` module

use std::path::PathBuf;

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use pyo3::types::PyBytes;

use super::{Bone, Geometry, Influence, Mesh, Result, RiggedMesh, TriangleMesh, Vertex};
use crate::python::{PySource, PyTextSource};

create_exception!(
    libfleasion.mesh,
    MeshError,
    PyValueError,
    "A mesh, a CSG mesh or an OBJ document is malformed."
);

impl From<super::MeshError> for PyErr {
    fn from(error: super::MeshError) -> Self {
        return match error {
            super::MeshError::File(error) => error.into(),
            error => MeshError::new_err(error.to_string()),
        };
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
    /// The highest level of detail of a FileMesh, from data or a file.
    /// Skinning and facial animation data are skipped, not validated
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, source: PySource) -> Result<Self> {
        py.detach(|| Self::read(source.as_source()))
    }

    /// The geometry in OBJ text or an OBJ file. Comments, groups, materials
    /// and other records this module has no use for are skipped
    #[staticmethod]
    #[pyo3(name = "from_obj")]
    fn py_from_obj(py: Python<'_>, text: PyTextSource) -> Result<Self> {
        py.detach(|| Self::from_obj(text.as_source()))
    }

    /// The mesh as a FileMesh v2, with 40-byte vertices that keep their
    /// colors and tangent bytes, or `None` once written to `out`
    #[pyo3(name = "to_v2", signature = (*, out = None))]
    fn py_to_v2(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(self.to_v2()?, out.as_deref()))
    }

    /// The mesh as OBJ, with vertex colors on the `v` records, or `None`
    /// once written to `out`
    #[pyo3(name = "to_obj", signature = (*, out = None))]
    fn py_to_obj(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(TriangleMesh::to_obj(self)?, out.as_deref()))
    }

    /// How many vertices the mesh has
    #[getter]
    fn get_vertex_count(&self) -> usize {
        TriangleMesh::vertex_count(self)
    }

    /// How many triangles the mesh has
    #[getter]
    fn get_face_count(&self) -> usize {
        TriangleMesh::face_count(self)
    }

    /// The mesh's triangles, as flat arrays ready to draw
    #[pyo3(name = "geometry")]
    fn py_geometry(&self) -> Geometry {
        TriangleMesh::geometry(self)
    }

    fn __repr__(&self) -> String {
        format!(
            "<Mesh with {} vertices and {} faces>",
            self.vertices.len(),
            self.faces.len()
        )
    }
}

/// Floats as their native-endian bytes, which `numpy.frombuffer` reads as
/// `float32`
fn float_bytes<'py>(py: Python<'py>, values: &[f32]) -> Bound<'py, PyBytes> {
    let bytes: Vec<u8> = values
        .iter()
        .flat_map(|value| value.to_ne_bytes())
        .collect();
    return PyBytes::new(py, &bytes);
}

#[pymethods]
impl Geometry {
    /// The highest level of detail of a FileMesh, from data or a file,
    /// without the GIL
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, source: PySource) -> Result<Self> {
        py.detach(|| Self::read(source.as_source()))
    }

    /// The geometry of OBJ text or an OBJ file, without the GIL. Corners
    /// without a normal take their triangle's
    #[staticmethod]
    #[pyo3(name = "from_obj")]
    fn py_from_obj(py: Python<'_>, text: PyTextSource) -> Result<Self> {
        py.detach(|| Self::from_obj(text.as_source()))
    }

    /// A white box of `size` centered on the origin, with flat faces
    #[staticmethod]
    #[pyo3(name = "cuboid")]
    fn py_cuboid(size: crate::rbx::Vector3) -> Self {
        Self::cuboid([size.x, size.y, size.z].map(f64::from))
    }

    /// Every corner's position, `x, y, z`, as native-endian `float32` bytes
    #[getter]
    fn get_positions<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        float_bytes(py, self.positions())
    }

    /// Every corner's normal, `x, y, z`, as native-endian `float32` bytes,
    /// not necessarily of unit length
    #[getter]
    fn get_normals<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        float_bytes(py, self.normals())
    }

    /// Every corner's color, `r, g, b` from 0 to 1, as native-endian
    /// `float32` bytes
    #[getter]
    fn get_colors<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        float_bytes(py, self.colors())
    }

    /// How many triangles there are
    #[getter]
    fn get_triangle_count(&self) -> usize {
        self.triangle_count()
    }

    /// How many vertices the source mesh has, used or not
    #[getter]
    fn get_vertex_count(&self) -> usize {
        self.vertex_count()
    }

    fn __repr__(&self) -> String {
        format!(
            "<Geometry with {} triangles of {} vertices>",
            self.triangle_count(),
            self.vertex_count()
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
    /// The skinned mesh in a FileMesh, from data or a file, or `None` if
    /// it has no skeleton
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(py: Python<'_>, source: PySource) -> Result<Option<Self>> {
        py.detach(|| Self::read(source.as_source()))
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

/// Whether some data or a file is a FileMesh of a version this module
/// reads. Only checks the header; a file that can't be read is not a mesh
#[pyfunction]
fn is_mesh(py: Python<'_>, source: PySource) -> bool {
    py.detach(|| super::is_mesh(source.as_source()))
}

/// The highest level of detail of a FileMesh as OBJ, or `None` once
/// written to `out`
#[pyfunction(signature = (source, *, out = None))]
fn to_obj(py: Python<'_>, source: PySource, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(super::to_obj(source.as_source())?, out.as_deref()))
}

/// OBJ text or an OBJ file as a FileMesh v2, keeping vertex colors, or
/// `None` once written to `out`
#[pyfunction(signature = (text, *, out = None))]
fn obj_to_mesh(
    py: Python<'_>,
    text: PyTextSource,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(super::obj_to_mesh(text.as_source())?, out.as_deref()))
}

/// Whether a FileMesh has a skeleton. Reads only the skeleton, not the
/// geometry; a file that can't be read has none
#[pyfunction]
fn is_rigged(py: Python<'_>, source: PySource) -> bool {
    py.detach(|| super::is_rigged(source.as_source()))
}

/// A skinned mesh as a binary glTF 2.0 file, or `None` once written to
/// `out`. Fails if the mesh has no skeleton or no faces
#[pyfunction(signature = (source, *, out = None))]
fn export_glb(py: Python<'_>, source: PySource, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(super::export_glb(source.as_source())?, out.as_deref()))
}

/// Roblox FileMesh: reading every version, writing v2, converting to and
/// from Wavefront OBJ, flat triangle arrays for viewers, and exporting
/// skinned meshes as binary glTF
#[pymodule(submodule, module = "libfleasion")]
pub mod mesh {
    #[pymodule_export]
    use super::{
        Bone, Geometry, Influence, Mesh, RiggedMesh, Vertex, export_glb, is_mesh, is_rigged,
        obj_to_mesh, to_obj,
    };
    use pyo3::prelude::*;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add("MeshError", py.get_type::<super::MeshError>())?;

        // The protocols are typing constructs, so they are declared in Python
        let protocols = py.import("libfleasion._mesh_protocols")?;
        for name in ["MeshVertex", "TriangleMesh"] {
            module.add(name, protocols.getattr(name)?)?;
        }
        return Ok(());
    }
}
