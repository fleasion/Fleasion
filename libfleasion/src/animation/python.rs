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
use crate::python::PySource;
use crate::python::enums::{EnumClass, PyEnum, py_enum};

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

#[pymethods]
impl RigPart {
    fn __repr__(&self) -> String {
        format!("RigPart(name={:?}, size={:?})", self.name, self.size)
    }
}

#[pymethods]
impl Playback {
    /// Play an animation, from data or a file, on the model of the rig its
    /// poses move, from `rigs`, or on a loose block for each posed part when
    /// `rigs` has no model of that rig. Reads without the GIL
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
            let rig = super::rig_of(&keyframes, false);
            let document = rigs
                .iter()
                .find(|(known, _)| *known == rig && rig != Rig::Unknown)
                .map(|(_, document)| crate::rbx::decode(document.as_source()))
                .transpose()?;
            return Self::new(keyframes, document.as_ref());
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
        for frame in self.transforms(time) {
            let [x, y, z] = frame.position.to_array();
            let columns = frame.rotation.to_cols_array();
            let matrix = [
                columns[0], columns[1], columns[2], 0., columns[3], columns[4], columns[5], 0.,
                columns[6], columns[7], columns[8], 0., x, y, z, 1.,
            ];
            bytes.extend(
                matrix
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
        module.add(
            "AnimationError",
            module.py().get_type::<super::AnimationError>(),
        )
    }
}
