//! The Python side of animations: forwarders that release the GIL, rigs
//! as plain strings, `AnimationError`, and the `libfleasion.animation`
//! module

use std::collections::BTreeMap;
use std::convert::Infallible;

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyString;

use super::{Keyframe, Rig};

create_exception!(
    libfleasion.animation,
    AnimationError,
    PyValueError,
    "An animation could not be read or converted."
);

impl From<super::AnimationError> for PyErr {
    fn from(error: super::AnimationError) -> Self {
        AnimationError::new_err(error.to_string())
    }
}

// A rig is its name in Python: 'R6', 'R15' or 'unknown'
impl<'py> IntoPyObject<'py> for Rig {
    type Target = PyString;
    type Output = Bound<'py, PyString>;
    type Error = Infallible;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        Ok(PyString::new(py, self.name()))
    }
}

// Accepts 'R6' or 'R15', including Fleasion's Rig members, which are strings
impl<'a, 'py> FromPyObject<'a, 'py> for Rig {
    type Error = PyErr;

    fn extract(object: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        return match object.extract::<&str>()? {
            "R6" => Ok(Self::R6),
            "R15" => Ok(Self::R15),
            other => Err(PyValueError::new_err(format!(
                "the target rig must be 'R6' or 'R15', not {other:?}"
            ))),
        };
    }
}

#[pymethods]
impl Keyframe {
    /// Seconds from the start of the animation
    #[getter]
    fn get_time(&self) -> f64 {
        self.time
    }

    /// The transform of each posed part relative to its joint's rest pose,
    /// by part name, as X, Y, Z and the rotation matrix row by row
    #[getter]
    fn get_poses(&self) -> BTreeMap<&str, [f64; 12]> {
        self.poses
            .iter()
            .map(|(part, frame)| (part.as_str(), frame.components()))
            .collect()
    }

    fn __repr__(&self) -> String {
        format!(
            "<Keyframe at {}s posing {} parts>",
            self.time,
            self.poses.len()
        )
    }
}

/// The keyframes of every KeyframeSequence and CurveAnimation in a
/// document, for playback, with every part posed in every keyframe
#[pyfunction]
fn keyframes(py: Python<'_>, data: &[u8]) -> Result<Vec<Keyframe>, super::AnimationError> {
    py.detach(|| super::keyframes(data))
}

/// The rig an animation's poses move. With `strict`, a pose of anything but
/// a player body part makes the rig unknown
#[pyfunction(signature = (data, *, strict = true))]
fn detect_rig(py: Python<'_>, data: &[u8], strict: bool) -> Rig {
    py.detach(|| super::detect_rig(data, strict))
}

/// The document as XML with every CurveAnimation converted to a
/// KeyframeSequence
#[pyfunction]
fn to_keyframes(py: Python<'_>, data: &[u8]) -> Result<Vec<u8>, super::AnimationError> {
    py.detach(|| super::to_keyframes(data))
}

/// The document as XML with every KeyframeSequence converted to a
/// CurveAnimation
#[pyfunction]
fn to_curves(py: Python<'_>, data: &[u8]) -> Result<Vec<u8>, super::AnimationError> {
    py.detach(|| super::to_curves(data))
}

/// The animation as XML keyframes retargeted to the `target` rig, R6 or R15
#[pyfunction]
fn convert_rig(py: Python<'_>, data: &[u8], target: Rig) -> Result<Vec<u8>, super::AnimationError> {
    py.detach(|| super::convert_rig(data, target))
}

/// Roblox animations: poses for playback, rig detection, CurveAnimation
/// and KeyframeSequence conversion, and R6 and R15 retargeting
#[pymodule(submodule, module = "libfleasion")]
pub mod animation {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{Keyframe, convert_rig, detect_rig, keyframes, to_curves, to_keyframes};

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add(
            "AnimationError",
            module.py().get_type::<super::AnimationError>(),
        )
    }
}
