//! The Python side of the spring: Python-only methods, conversions from
//! Python values, the Python exception for each error, and the
//! `libfleasion.spring` module

use pyo3::exceptions::{PyOverflowError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::PyFloat;

use super::{EvaluationError, Precision, PrecisionError, Spring, SpringState, SpringTuning};

#[pymethods]
impl SpringTuning {
    fn __repr__(&self) -> String {
        format!(
            "SpringTuning(damping={:?}, speed={:?})",
            self.damping, self.speed
        )
    }

    // Lets copy and pickle rebuild the class through its constructor
    fn __getnewargs__(&self) -> (f64, f64) {
        (self.damping, self.speed)
    }
}

// Accepts the class or a plain `(damping, speed)` tuple
impl<'a, 'py> FromPyObject<'a, 'py> for SpringTuning {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        if let Ok(tuning) = obj.cast::<Self>() {
            return Ok(*tuning.get());
        }
        let (damping, speed) = obj.extract()?;
        return Ok(Self::new(damping, speed));
    }
}

#[pymethods]
impl SpringState {
    fn __repr__(&self) -> String {
        format!(
            "SpringState(position={:?}, velocity={:?})",
            self.position, self.velocity
        )
    }

    // Lets copy and pickle rebuild the class through its constructor
    fn __getnewargs__(&self) -> (f64, f64) {
        (self.position, self.velocity)
    }
}

// Accepts the class or a plain `(position, velocity)` tuple
impl<'a, 'py> FromPyObject<'a, 'py> for SpringState {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        if let Ok(state) = obj.cast::<Self>() {
            return Ok(*state.get());
        }
        let (position, velocity) = obj.extract()?;
        return Ok(Self::new(position, velocity));
    }
}

// A precision is a plain float in Python, checked on the way in
impl<'a, 'py> FromPyObject<'a, 'py> for Precision {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        let value: f64 = obj.extract()?;
        return Ok(Self::new(value)?);
    }
}

impl<'py> IntoPyObject<'py> for Precision {
    type Target = PyFloat;
    type Output = Bound<'py, PyFloat>;
    type Error = std::convert::Infallible;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        self.0.into_pyobject(py)
    }
}

impl From<PrecisionError> for PyErr {
    fn from(error: PrecisionError) -> Self {
        PyValueError::new_err(error.to_string())
    }
}

impl From<EvaluationError> for PyErr {
    fn from(error: EvaluationError) -> Self {
        match error {
            EvaluationError::ZeroSpeed => PyZeroDivisionError::new_err(error.to_string()),
            EvaluationError::ExpOverflow => PyOverflowError::new_err(error.to_string()),
            EvaluationError::InfiniteAngle => PyValueError::new_err(error.to_string()),
        }
    }
}

#[pymethods]
impl Spring {
    /// A spring for values between 0 and 1, such as opacity or progress,
    /// with `Precision::UNIT`
    #[staticmethod]
    #[pyo3(signature = (position = 0.0, tuning = SpringTuning::default()))]
    fn unit(position: f64, tuning: SpringTuning) -> Self {
        Self::new(position, tuning, Precision::UNIT)
    }

    fn __repr__(&self) -> String {
        format!(
            "Spring(target={:?}, tuning={:?}, precision={:?})",
            self.target,
            self.tuning,
            self.precision.get()
        )
    }

    // Copy and pickle rebuild the spring through its constructor, then
    // restore the last rebase from the state
    fn __getnewargs__(&self) -> (f64, SpringTuning, Precision) {
        (self.target, self.tuning, self.precision)
    }

    fn __getstate__(&self) -> SpringState {
        self.start
    }

    fn __setstate__(&mut self, start: SpringState) {
        self.start = start;
    }
}

/// A damped spring solved in closed form, so it can be read or retargeted at
/// any time
#[pymodule(submodule, module = "libfleasion")]
pub mod spring {
    #[pymodule_export]
    use crate::spring::{Spring, SpringState, SpringTuning};

    #[pymodule_export]
    const DEFAULT_PRECISION: f64 = crate::spring::Precision::DEFAULT.get();

    #[pymodule_export]
    const UNIT_PRECISION: f64 = crate::spring::Precision::UNIT.get();
}
