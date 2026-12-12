//! The Python side of animations: forwarders that release the GIL, rigs
//! as plain strings, `AnimationError`, and the `libfleasion.animation`
//! module

use std::collections::BTreeMap;
use std::path::PathBuf;

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::{Keyframe, Rig};
use crate::python::PySource;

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

#[pymethods]
impl Rig {
    /// The rig's name: `R6`, `R15` or `unknown`
    fn __str__(&self) -> &'static str {
        self.name()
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
    /// by part name
    #[getter]
    fn get_poses(&self) -> BTreeMap<&str, crate::rbx::CFrame> {
        self.poses
            .iter()
            .map(|(part, &frame)| (part.as_str(), frame.into()))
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
/// CurveAnimation, or `None` once written to `out`
#[pyfunction(signature = (source, *, out = None))]
fn to_curves(py: Python<'_>, source: PySource, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(super::to_curves(source.as_source())?, out.as_deref()))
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

/// Roblox animations: poses for playback, rig detection, CurveAnimation
/// and KeyframeSequence conversion, and R6 and R15 retargeting
#[pymodule(submodule, module = "libfleasion")]
pub mod animation {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{Keyframe, Rig, convert_rig, detect_rig, keyframes, to_curves, to_keyframes};

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add(
            "AnimationError",
            module.py().get_type::<super::AnimationError>(),
        )
    }
}
