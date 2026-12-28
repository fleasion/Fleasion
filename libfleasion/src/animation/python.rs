//! The Python side of animations: forwarders that release the GIL, rigs
//! as plain strings, `AnimationError`, and the `libfleasion.animation`
//! module

use std::collections::BTreeMap;
use std::path::PathBuf;

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;

use pyo3::types::{PyBytes, PyMapping};

use super::{Keyframe, Playback, Rig, RigPart};
use crate::mesh::Geometry;
use crate::python::PySource;
use crate::python::enums::{EnumClass, PyEnum, py_enum};
use crate::rbx::{Color3, Vector3};
use crate::transform::Transform;

create_exception!(
    libfleasion.animation,
    AnimationError,
    PyValueError,
    "An animation could not be read or converted."
);

impl From<super::AnimationError> for PyErr {
    fn from(error: super::AnimationError) -> Self {
        return match error {
            super::AnimationError::Rbx(crate::rbx::RbxError::File(error)) => error.into(),
            error => AnimationError::new_err(error.to_string()),
        };
    }
}

impl PyEnum for Rig {
    const NAME: &'static str = "Rig";
    const MODULE: &'static str = "libfleasion.animation";
    const DOC: &'static str = "The avatar rig an animation moves.";
    const VARIANTS: &'static [Self] = &Self::ALL;

    /// The rig's name: `R6`, `R15` or `unknown`
    fn value(self) -> &'static str {
        self.name()
    }

    fn class_cell() -> &'static PyOnceLock<EnumClass> {
        static CLASS: PyOnceLock<EnumClass> = PyOnceLock::new();
        &CLASS
    }
}

py_enum!(Rig);

#[pymethods]
impl Keyframe {
    /// Seconds from the start of the animation
    #[getter]
    fn get_time(&self) -> f64 {
        self.time
    }

    /// The transform of each posed part relative to its joint's rest pose,
    /// by part name
    #[getter]
    fn get_poses(&self) -> &BTreeMap<String, Transform> {
        &self.poses
    }

    fn __repr__(&self) -> String {
        format!(
            "<Keyframe at {}s posing {} parts>",
            self.time,
            self.poses.len()
        )
    }
}

#[pymethods]
impl RigPart {
    /// The part's name, which the animation's poses use
    #[getter]
    fn get_name(&self) -> &str {
        &self.name
    }

    /// The part's size in studs
    #[getter]
    fn get_size(&self) -> Vector3 {
        self.size
    }

    /// How see-through Roblox draws the part, from 0 for opaque to 1 for
    /// invisible, as the HumanoidRootPart is
    #[getter]
    fn get_transparency(&self) -> f32 {
        self.transparency
    }

    /// The part's color. Its mesh is white, for a viewer to draw in this
    /// color or any other
    #[getter]
    fn get_color(&self) -> Color3 {
        self.color
    }

    /// The triangles to draw the part with, in its own space: its body
    /// part's mesh, or a box of its size
    #[getter]
    fn get_geometry(&self) -> Geometry {
        Geometry::clone(&self.geometry)
    }

    fn __repr__(&self) -> String {
        format!(
            "RigPart(name={:?}, size={})",
            self.name,
            self.size.__repr__()
        )
    }
}

#[pymethods]
impl Playback {
    /// Play an animation, from data or a file, on the model of the rig its
    /// poses move: the one in `rigs`, or the built-in one. An animation of
    /// neither player rig gets a loose block for each posed part. Reads
    /// without the GIL
    #[staticmethod]
    #[pyo3(name = "read", signature = (source, *, rigs = None))]
    fn py_read(
        py: Python<'_>,
        source: PySource,
        rigs: Option<&Bound<'_, PyMapping>>,
    ) -> PyResult<Self> {
        let rigs = match rigs {
            Some(rigs) => rigs
                .items()?
                .iter()
                .map(|item| item.extract::<(Rig, PySource)>())
                .collect::<PyResult<Vec<_>>>()?,
            None => Vec::new(),
        };
        let playback = py.detach(|| {
            let keyframes = super::keyframes(source.as_source())?;
            let rig = super::rig_of_keyframes(&keyframes);
            let document = rigs
                .iter()
                .find(|(known, _)| *known == rig && rig != Rig::Unknown)
                .map(|(_, document)| crate::rbx::decode(document.as_source()))
                .transpose()?;
            return match document {
                Some(document) => Self::new(keyframes, Some(&document)),
                None => Self::on_built_in_rig(keyframes),
            };
        });
        return Ok(playback?);
    }

    /// The rig's parts, in the order `transforms` gives them
    #[getter]
    fn get_parts(&self) -> Vec<RigPart> {
        self.parts().to_vec()
    }

    /// The rig the parts belong to, or `Rig.UNKNOWN` for loose blocks
    #[getter]
    fn get_rig(&self) -> Rig {
        self.rig()
    }

    /// The time of the last keyframe, in seconds
    #[getter]
    fn get_duration(&self) -> f64 {
        self.duration()
    }

    /// Every part's world transform at `time` seconds, clamped to the
    /// animation, as sixteen native-endian `float32` values per part: a 4x4
    /// matrix in OpenGL's column-major order, for `glMultMatrixf`
    #[pyo3(name = "transforms")]
    fn py_transforms<'py>(&self, py: Python<'py>, time: f64) -> Bound<'py, PyBytes> {
        let mut bytes = Vec::with_capacity(self.parts().len() * 64);
        for transform in self.transforms(time) {
            bytes.extend(
                transform
                    .to_cols_array()
                    .iter()
                    .flat_map(|&value| (value as f32).to_ne_bytes()),
            );
        }
        return PyBytes::new(py, &bytes);
    }

    fn __repr__(&self) -> String {
        format!(
            "<Playback of {}s on {} parts of a {} rig>",
            self.duration(),
            self.parts().len(),
            self.rig().name()
        )
    }
}

/// The keyframes of every KeyframeSequence and CurveAnimation in a
/// document, from data or a file, for playback, with every part posed in
/// every keyframe
#[pyfunction]
fn keyframes(py: Python<'_>, source: PySource) -> Result<Vec<Keyframe>, super::AnimationError> {
    py.detach(|| super::keyframes(source.as_source()))
}

/// The rig an animation's poses move. With `strict`, a pose of anything but
/// a player body part makes the rig unknown; so does a file that can't be
/// read
#[pyfunction(signature = (source, *, strict = true))]
fn detect_rig(py: Python<'_>, source: PySource, strict: bool) -> Rig {
    py.detach(|| super::detect_rig(source.as_source(), strict))
}

/// The document as XML with every CurveAnimation converted to a
/// KeyframeSequence, or `None` once written to `out`
#[pyfunction(signature = (source, *, out = None))]
fn to_keyframes(
    py: Python<'_>,
    source: PySource,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(super::to_keyframes(source.as_source())?, out.as_deref()))
}

/// The document as XML with every KeyframeSequence converted to a
/// CurveAnimation, or `None` once written to `out`. With a `rig`, an
/// animation of the other player rig is retargeted to it first
#[pyfunction(signature = (source, *, rig = None, out = None))]
fn to_curves(
    py: Python<'_>,
    source: PySource,
    rig: Option<Rig>,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(super::to_curves(source.as_source(), rig)?, out.as_deref()))
}

/// The animation as XML keyframes retargeted to the `target` rig, R6 or
/// R15, or `None` once written to `out`
#[pyfunction(signature = (source, target, *, out = None))]
fn convert_rig(
    py: Python<'_>,
    source: PySource,
    target: Rig,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| {
        let converted = super::convert_rig(source.as_source(), target)?;
        return crate::python::output(converted, out.as_deref());
    })
}

/// Roblox animations: poses for playback on a rig, rig detection,
/// CurveAnimation and KeyframeSequence conversion, and R6 and R15
/// retargeting
#[pymodule(submodule, module = "libfleasion")]
pub mod animation {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{
        Keyframe, Playback, RigPart, convert_rig, detect_rig, keyframes, to_curves, to_keyframes,
    };

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        crate::python::enums::add::<super::Rig>(module)?;
        module.add("CURVES_VERSION", crate::animation::CURVES_VERSION)?;
        module.add("RIG_VERSION", crate::animation::RIG_VERSION)?;
        module.add(
            "AnimationError",
            module.py().get_type::<super::AnimationError>(),
        )
    }
}
