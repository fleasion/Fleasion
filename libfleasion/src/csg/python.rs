//! The Python side of CSG meshes: constructors, forwarders that release the
//! GIL, and the `libfleasion.csg` module. Errors are `libfleasion.mesh`'s
//! `MeshError`

use std::path::PathBuf;

use pyo3::prelude::*;

use super::{CsgMesh, CsgVertex, DEFAULT_NAME, Decomposition, MeshReplacement, Result};
use crate::mesh::python::bytes_repr;
use crate::mesh::{Geometry, TriangleMesh};
use crate::python::PyTextSource;
use crate::rbx::python::PyDocument;

#[pymethods]
impl CsgVertex {
    #[new]
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (
        position,
        normal = [0., 1., 0.],
        color = [255; 4],
        extra = [1, 0, 0, 0],
        uv = [0.; 2],
        studs = [0.; 2],
        decal = [0.; 2],
        tangent = [1., 0., 0.],
        edges = [0.; 4]
    ))]
    fn py_new(
        position: [f64; 3],
        normal: [f64; 3],
        color: [u8; 4],
        extra: [u8; 4],
        uv: [f64; 2],
        studs: [f64; 2],
        decal: [f64; 2],
        tangent: [f64; 3],
        edges: [f64; 4],
    ) -> Self {
        Self {
            position,
            normal,
            color,
            extra,
            uv,
            studs,
            decal,
            tangent,
            edges,
        }
    }

    /// Reads one unmasked v2 to v4 vertex record
    #[staticmethod]
    #[pyo3(name = "read")]
    fn py_read(data: &[u8]) -> Result<Self> {
        Self::read(data)
    }

    fn __repr__(&self) -> String {
        format!(
            "CsgVertex(position={:?}, normal={:?}, color={}, extra={}, uv={:?}, studs={:?}, decal={:?}, tangent={:?}, edges={:?})",
            self.position,
            self.normal,
            bytes_repr(&self.color),
            bytes_repr(&self.extra),
            self.uv,
            self.studs,
            self.decal,
            self.tangent,
            self.edges
        )
    }

    // Lets copy and pickle rebuild the class through its constructor
    #[allow(clippy::type_complexity)]
    fn __getnewargs__(
        &self,
    ) -> (
        [f64; 3],
        [f64; 3],
        [u8; 4],
        [u8; 4],
        [f64; 2],
        [f64; 2],
        [f64; 2],
        [f64; 3],
        [f64; 4],
    ) {
        (
            self.position,
            self.normal,
            self.color,
            self.extra,
            self.uv,
            self.studs,
            self.decal,
            self.tangent,
            self.edges,
        )
    }
}

#[pymethods]
impl CsgMesh {
    #[new]
    #[pyo3(signature = (vertices, indices, boundaries = None))]
    fn py_new(vertices: Vec<CsgVertex>, indices: Vec<u32>, boundaries: Option<Vec<u32>>) -> Self {
        Self {
            vertices,
            indices,
            boundaries: boundaries.unwrap_or_default(),
            version: 2,
        }
    }

    /// Reads a CSGMDL blob. Version 5 meshes hold only their visible
    /// surface; with `visual_only`, earlier ones drop their other submeshes
    /// too
    #[staticmethod]
    #[pyo3(name = "read", signature = (data, *, visual_only = false))]
    fn py_read(py: Python<'_>, data: &[u8], visual_only: bool) -> Result<Self> {
        py.detach(|| {
            let mut mesh = Self::read(data)?;
            if visual_only {
                mesh.retain_visual();
            }
            return Ok(mesh);
        })
    }

    /// The geometry in OBJ text or an OBJ file, with a tangent computed for
    /// every vertex
    #[staticmethod]
    #[pyo3(name = "from_obj")]
    fn py_from_obj(py: Python<'_>, text: PyTextSource) -> Result<Self> {
        py.detach(|| Self::from_obj(text.as_source()))
    }

    /// Vertices in file order
    #[getter]
    fn get_vertices(&self) -> Vec<CsgVertex> {
        self.vertices.clone()
    }

    /// Triangles, three indices into `vertices` each
    #[getter]
    fn get_indices(&self) -> &[u32] {
        &self.indices
    }

    /// Where each submesh starts and ends in `indices`, from 0 to the
    /// length. Empty when the whole mesh is one surface
    #[getter]
    fn get_boundaries(&self) -> &[u32] {
        &self.boundaries
    }

    /// The CSGMDL version the mesh was read from, or 2 for a new mesh
    #[getter]
    fn get_version(&self) -> u32 {
        self.version
    }

    /// Triangles, three indices into `vertices` each, across every submesh
    #[getter]
    fn get_faces(&self) -> Vec<[u32; 3]> {
        self.faces().to_vec()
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

    /// The mesh's triangles, as flat arrays ready to draw. Triangles that
    /// repeat a vertex are left out, as they are from `to_obj`
    #[pyo3(name = "geometry")]
    fn py_geometry(&self) -> Geometry {
        TriangleMesh::geometry(self)
    }

    /// The mesh as a CSGMDL blob of the given version, from 2 to 5, or
    /// `None` once written to `out`
    #[pyo3(name = "encode", signature = (version, *, out = None))]
    fn py_encode(
        &self,
        py: Python<'_>,
        version: u32,
        out: Option<PathBuf>,
    ) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(self.encode(version)?, out.as_deref()))
    }

    /// OBJ for viewing, as one object named `name` with a group per
    /// submesh, or `None` once written to `out`
    #[pyo3(name = "to_obj", signature = (name = DEFAULT_NAME, *, out = None))]
    fn py_to_obj(
        &self,
        py: Python<'_>,
        name: &str,
        out: Option<PathBuf>,
    ) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(self.to_named_obj(name)?, out.as_deref()))
    }

    /// OBJ to edit and import again, with V flipped to point up, or `None`
    /// once written to `out`
    #[pyo3(name = "intermediary", signature = (*, out = None))]
    fn py_intermediary(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| crate::python::output(self.intermediary()?, out.as_deref()))
    }

    fn __repr__(&self) -> String {
        format!(
            "<CsgMesh v{} with {} vertices and {} faces>",
            self.version,
            self.vertices.len(),
            self.indices.len() / 3
        )
    }
}

/// OBJ text or an OBJ file as a CSGMDL blob of the given version, or `None`
/// once written to `out`. Fails if the OBJ has no faces
#[pyfunction(signature = (text, version, *, out = None))]
fn obj_to_csgmdl(
    py: Python<'_>,
    text: PyTextSource,
    version: u32,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let blob = super::obj_to_csgmdl(text.as_source(), version)?;
        return crate::python::output(blob, out.as_deref());
    })
}

/// The embedded document in a SolidModel's `ChildData`, or `None` if it has
/// none. With `fill_missing`, operations without geometry of their own get
/// a copy of the union's
#[pyfunction(signature = (document, *, fill_missing = false))]
fn child_document(
    py: Python<'_>,
    document: &PyDocument,
    fill_missing: bool,
) -> Result<Option<PyDocument>> {
    let child = py.detach(|| super::child_document(&document.read_detached(), fill_missing))?;
    return Ok(child.map(PyDocument::new));
}

/// A SolidModel's visible surface, with the name to export it under. The
/// mesh is one shared object, not copied on each access
#[pyclass(name = "VisualMesh", module = "libfleasion.csg", frozen)]
pub struct PyVisualMesh {
    /// The name of the model's first named root, or `CSGMesh` if no root
    /// has a name
    #[pyo3(get)]
    name: String,
    /// The surface, without the faces Roblox hides
    #[pyo3(get)]
    mesh: Py<CsgMesh>,
}

#[pymethods]
impl PyVisualMesh {
    /// The surface as OBJ, one object under the model's name with a group
    /// per submesh, or `None` once written to `out`, without the GIL
    #[pyo3(signature = (*, out = None))]
    fn to_obj(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        let mesh = self.mesh.get();
        py.detach(|| crate::python::output(mesh.to_named_obj(&self.name)?, out.as_deref()))
    }

    fn __repr__(&self, py: Python<'_>) -> String {
        let mesh = self.mesh.borrow(py);
        format!(
            "<VisualMesh '{}' with {} vertices and {} faces>",
            self.name,
            mesh.vertices.len(),
            mesh.indices.len() / 3
        )
    }
}

/// The visible surface of a SolidModel, named after its first named root,
/// without the GIL
#[pyfunction]
fn visual_mesh(py: Python<'_>, document: &PyDocument) -> PyResult<PyVisualMesh> {
    let visual = py.detach(|| super::visual_mesh(&document.read_detached()))?;
    return Ok(PyVisualMesh {
        name: visual.name,
        mesh: Py::new(py, visual.mesh)?,
    });
}

#[pymethods]
impl MeshReplacement {
    #[new]
    fn py_new(roots: usize, version: u32) -> Self {
        Self { roots, version }
    }

    fn __getnewargs__(&self) -> (usize, u32) {
        (self.roots, self.version)
    }

    fn __repr__(&self) -> String {
        format!(
            "MeshReplacement(roots={}, version={})",
            self.roots, self.version
        )
    }
}

#[pymethods]
impl Decomposition {
    fn __repr__(&self) -> String {
        format!(
            "<Decomposition with {} bytes of OBJ and {} of MTL>",
            self.obj.len(),
            self.mtl.len()
        )
    }
}

/// The operations in a SolidModel's `ChildData` as OBJ, each in place in
/// the model, with the material library the OBJ names as `mtl_name`. `None`
/// if there are no operations with geometry
#[pyfunction(signature = (document, *, mtl_name = "materials.mtl"))]
fn decompose(
    py: Python<'_>,
    document: &PyDocument,
    mtl_name: &str,
) -> Result<Option<Decomposition>> {
    py.detach(|| super::decompose(&document.read_detached(), mtl_name))
}

/// Writes the decomposed OBJ to `path` and its material library beside
/// it, named after `path` with an `.mtl` extension. Returns `False` and
/// writes nothing if there are no operations with geometry
#[pyfunction]
fn decompose_to(py: Python<'_>, document: &PyDocument, path: PathBuf) -> Result<bool> {
    py.detach(|| super::decompose_to(&document.read_detached(), path))
}

/// The CSG mesh of the first operation or union in the document, as OBJ
/// to edit and import again, or `None` once written to `out`
#[pyfunction(signature = (document, *, roots_only = true, out = None))]
fn mesh_intermediary(
    py: Python<'_>,
    document: &PyDocument,
    roots_only: bool,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let obj = super::mesh_intermediary(&document.read_detached(), roots_only)?;
        return crate::python::output(obj, out.as_deref());
    })
}

/// Whether any root operation or union has a CSG mesh of a version this
/// module reads
#[pyfunction]
fn has_mesh(py: Python<'_>, document: &PyDocument) -> bool {
    py.detach(|| super::has_mesh(&document.read_detached()))
}

/// Replaces the geometry of every root operation and union with OBJ text
/// or an OBJ file, giving how many roots changed and the CSGMDL version
/// written
#[pyfunction(signature = (document, text, *, version = None))]
fn replace_mesh(
    py: Python<'_>,
    document: &PyDocument,
    text: PyTextSource,
    version: Option<u32>,
) -> Result<MeshReplacement> {
    py.detach(|| super::replace_mesh(&mut document.write_detached(), text.as_source(), version))
}

/// The version of a CSGMDL blob, or `None` if it isn't one of version 2 to
/// 5. Only reads the header
#[pyfunction]
fn version(data: &[u8]) -> Option<u32> {
    super::version(data)
}

/// The data with Roblox's CSGMDL mask XORed over it, which both masks and
/// unmasks it
#[pyfunction]
fn xor_buffer(py: Python<'_>, data: &[u8]) -> Vec<u8> {
    py.detach(|| {
        let mut out = data.to_vec();
        super::xor_buffer(&mut out);
        return out;
    })
}

/// Roblox CSG meshes: the masked CSGMDL blobs in a SolidModel's `MeshData`,
/// their conversion to and from Wavefront OBJ, and SolidModel documents
#[pymodule(submodule, module = "libfleasion")]
pub mod csg {
    #[pymodule_export]
    use super::{
        CsgMesh, CsgVertex, Decomposition, PyVisualMesh, child_document, decompose, decompose_to,
        has_mesh, mesh_intermediary, obj_to_csgmdl, replace_mesh, version, visual_mesh, xor_buffer,
    };

    #[pymodule_export]
    use crate::csg::MeshReplacement;
}
