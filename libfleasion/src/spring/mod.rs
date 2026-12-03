//! A damped spring solved in closed form, so it can be read or retargeted at
//! any time
//!
//! ```
//! use libfleasion::spring::{Precision, Spring, SpringTuning};
//!
//! let mut spring = Spring::new(0.0, SpringTuning::new(1.1, 18.0), Precision::DEFAULT);
//! spring.target = 100.0;
//! let moving = spring.evaluate(0.15)?;
//! assert!(!spring.at_rest(moving));
//!
//! // Reverse direction while keeping the current position and velocity
//! spring.rebase(moving);
//! spring.target = 0.0;
//! let duration = spring.approximate_duration();
//! assert!(spring.at_rest(spring.evaluate(duration)?));
//! # Ok::<(), libfleasion::spring::EvaluationError>(())
//! ```
//!
//! Every type here is also a Python class, in `libfleasion.spring`. Python
//! callers may pass a plain `(a, b)` tuple wherever a [`SpringTuning`] or
//! [`SpringState`] is expected, and a float wherever a [`Precision`] is.

mod math_helper;
pub(crate) mod python;
#[cfg(test)]
mod tests;

use std::fmt;

use pyo3::prelude::*;

use math_helper::{envelope_time, exp, linear_envelope_time, two_exponential_time};

/// At rest, speed must also be below this many units of precision per second
const REST_SPEED_RATIO: f64 = 2.0;

/// [`Spring::approximate_duration`] aims slightly inside the precision, so
/// rounding in [`Spring::evaluate`] cannot leave a state exactly on the edge
const DURATION_MARGIN: f64 = 0.999;

/// Damping ratio and undamped angular frequency in radians per second
#[pyclass(
    module = "libfleasion.spring",
    frozen,
    eq,
    get_all,
    skip_from_py_object
)]
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct SpringTuning {
    /// Damping ratio. Below 1 the spring overshoots, 1 is critically damped,
    /// and above 1 it creeps into place
    pub damping: f64,
    /// Undamped angular frequency in radians per second; higher is snappier
    pub speed: f64,
}

impl Default for SpringTuning {
    fn default() -> Self {
        Self::new(1.0, 1.0)
    }
}

#[pymethods]
impl SpringTuning {
    #[new]
    pub fn new(damping: f64, speed: f64) -> Self {
        Self { damping, speed }
    }
}

/// Position in units and velocity in units per second
#[pyclass(
    module = "libfleasion.spring",
    frozen,
    eq,
    get_all,
    skip_from_py_object
)]
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct SpringState {
    /// Position in units
    pub position: f64,
    /// Velocity in units per second
    pub velocity: f64,
}

#[pymethods]
impl SpringState {
    #[new]
    pub fn new(position: f64, velocity: f64) -> Self {
        Self { position, velocity }
    }
}

/// How close to its target, in units, a spring must be to count as at rest.
/// Its speed must also be below twice this, in units per second
///
/// Always positive, so a spring always comes to rest once it settles. In
/// Python it is a plain float, checked wherever one is passed in.
#[derive(Clone, Copy, Debug, PartialEq, PartialOrd)]
pub struct Precision(f64);

impl Precision {
    /// Suited to values in pixels
    pub const DEFAULT: Self = Self(0.5);

    /// Suited to values between 0 and 1, such as opacity or progress. Finer
    /// than one step of 8-bit alpha
    pub const UNIT: Self = Self(0.001);

    pub fn new(value: f64) -> Result<Self, PrecisionError> {
        if value.is_nan() || value <= 0.0 {
            return Err(PrecisionError(value));
        }
        return Ok(Self(value));
    }

    pub const fn get(self) -> f64 {
        self.0
    }
}

/// A precision that is zero, negative, or NaN. Raised in Python as `ValueError`
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct PrecisionError(pub f64);

impl fmt::Display for PrecisionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "precision must be positive, not {}", self.0)
    }
}

impl std::error::Error for PrecisionError {}

/// Why [`Spring::evaluate`] could not produce a state. The messages and
/// Python exception types match the Python implementation it replaces
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EvaluationError {
    /// The tuning's speed is zero. Raised in Python as `ZeroDivisionError`
    ZeroSpeed,
    /// An exponential overflowed, as with a large negative elapsed time.
    /// Raised in Python as `OverflowError`
    ExpOverflow,
    /// The oscillation angle is infinite, as with an infinite elapsed time.
    /// Raised in Python as `ValueError`
    InfiniteAngle,
}

impl fmt::Display for EvaluationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::ZeroSpeed => "float division by zero",
            Self::ExpOverflow => "math range error",
            Self::InfiniteAngle => "math domain error",
        })
    }
}

impl std::error::Error for EvaluationError {}

/// A damped spring heading for a target, solved in closed form between rebases
#[pyclass(module = "libfleasion.spring", skip_from_py_object)]
#[derive(Clone, Copy, Debug)]
pub struct Spring {
    /// Where the spring is heading. Changing it keeps the last rebase
    #[pyo3(get, set)]
    pub target: f64,
    /// How the spring moves
    #[pyo3(get, set)]
    pub tuning: SpringTuning,
    /// How close to the target counts as at rest
    #[pyo3(get, set)]
    pub precision: Precision,
    start: SpringState,
}

impl Default for Spring {
    fn default() -> Self {
        Self::new(0.0, SpringTuning::default(), Precision::DEFAULT)
    }
}

#[pymethods]
impl Spring {
    /// Start at rest at `position`, with the target there too
    #[new]
    #[pyo3(signature = (position = 0.0, tuning = SpringTuning::default(), precision = Precision::DEFAULT))]
    pub fn new(position: f64, tuning: SpringTuning, precision: Precision) -> Self {
        Self {
            target: position,
            tuning,
            precision,
            start: SpringState::new(position, 0.0),
        }
    }

    /// The state the spring was last rebased to
    #[getter]
    pub fn start(&self) -> SpringState {
        self.start
    }

    /// Restart elapsed time from this position and velocity, keeping the
    /// target and tuning
    pub fn rebase(&mut self, state: SpringState) {
        self.start = state;
    }

    /// Sample the spring at a time in seconds since its last rebase
    pub fn evaluate(&self, elapsed: f64) -> Result<SpringState, EvaluationError> {
        let SpringTuning { damping, speed } = self.tuning;
        let time = speed * elapsed;
        let squared = damping * damping;

        // Under-dampened
        let (root, cos_part, sin_part) = if squared < 1.0 {
            let root = (1.0 - squared).sqrt();
            let decay = exp(-damping * time)? / root;
            let angle = root * time;
            if angle.is_infinite() {
                return Err(EvaluationError::InfiniteAngle);
            }
            let (sin, cos) = angle.sin_cos();
            (root, decay * cos, decay * sin)

        // Critically-dampened
        } else if squared == 1.0 {
            let decay = exp(-damping * time)?;
            (1.0, decay, decay * time)

        // Over-dampened
        } else {
            let root = (squared - 1.0).sqrt();
            let slow = exp((-damping + root) * time)? / (2.0 * root);
            let fast = exp((-damping - root) * time)? / (2.0 * root);
            (root, slow + fast, slow - fast)
        };

        if speed == 0.0 {
            return Err(EvaluationError::ZeroSpeed);
        }

        let offset = self.target - self.start.position;
        let remaining = root * cos_part + damping * sin_part;

        return Ok(SpringState {
            position: self.target - remaining * offset + sin_part / speed * self.start.velocity,
            velocity: speed * sin_part * offset
                + (root * cos_part - damping * sin_part) * self.start.velocity,
        });
    }

    /// The position alone at a time in seconds since the last rebase. In
    /// Python this skips building a state, which most animation frames need
    pub fn position_at(&self, elapsed: f64) -> Result<f64, EvaluationError> {
        return Ok(self.evaluate(elapsed)?.position);
    }

    /// Whether a state is close enough to the target and slow enough to stop
    pub fn at_rest(&self, state: SpringState) -> bool {
        let precision = self.precision.get();
        (self.target - state.position).abs() < precision
            && state.velocity.abs() < precision * REST_SPEED_RATIO
    }

    /// Seconds after the last rebase from which [`Spring::at_rest`] holds
    ///
    /// This is an upper bound from the decay envelope of the motion, so it is
    /// never early, and usually late by a small fraction of the whole motion.
    /// It is infinite when the spring never settles, such as without damping,
    /// and zero when the spring already starts at rest
    pub fn approximate_duration(&self) -> f64 {
        let SpringTuning { damping, speed } = self.tuning;
        let offset = self.start.position - self.target;
        let velocity = self.start.velocity;

        if offset.is_nan() || velocity.is_nan() {
            return f64::NAN;
        }
        if offset.is_infinite() || velocity.is_infinite() {
            return f64::INFINITY;
        }

        // Without decay the spring only stays at rest if it never moves
        if !(damping > 0.0 && speed > 0.0) {
            if offset == 0.0 && velocity == 0.0 {
                return 0.0;
            }
            return f64::INFINITY;
        }

        let distance_tolerance = self.precision.get() * DURATION_MARGIN;
        let speed_tolerance = distance_tolerance * REST_SPEED_RATIO;
        let squared = damping * damping;
        let distance_growth = velocity + damping * speed * offset;
        let speed_growth = speed * (speed * offset + damping * velocity);

        // Rest needs both bounds. Each side takes the tighter of two bounds with
        // min, which skips a NaN from overflow; if both sides of one are NaN,
        // there is no finite answer
        let settled = |distance_time: f64, speed_time: f64| {
            if distance_time.is_nan() || speed_time.is_nan() {
                return f64::INFINITY;
            }
            return distance_time.max(speed_time);
        };

        // Every regime stays under a line times its slowest exponential. This
        // is exact at critical damping and tight near it, where the other
        // bounds divide by a vanishing frequency
        let linear_distance = |rate: f64| {
            linear_envelope_time(
                offset.abs(),
                distance_growth.abs(),
                distance_tolerance,
                rate,
            )
        };
        let linear_speed = |rate: f64| {
            linear_envelope_time(velocity.abs(), speed_growth.abs(), speed_tolerance, rate)
        };

        if squared < 1.0 {
            // Both oscillating parts share one decaying envelope
            let damped_speed = speed * (1.0 - squared).sqrt();
            let rate = damping * speed;
            let distance = offset.hypot(distance_growth / damped_speed);
            let peak_speed = velocity.hypot(speed_growth / damped_speed);
            return settled(
                envelope_time(distance, distance_tolerance, rate).min(linear_distance(rate)),
                envelope_time(peak_speed, speed_tolerance, rate).min(linear_speed(rate)),
            );
        }

        if squared == 1.0 {
            return settled(linear_distance(speed), linear_speed(speed));
        }

        // Two decaying exponentials. The product of the rates is speed squared,
        // which keeps the slow rate accurate for heavy damping
        let fast = -speed * (damping + (squared - 1.0).sqrt());
        let slow = speed * speed / fast;
        let slow_part = (velocity - fast * offset) / (slow - fast);
        let fast_part = offset - slow_part;
        let rates = [-slow, -fast];
        return settled(
            two_exponential_time(
                [slow_part.abs(), fast_part.abs()],
                rates,
                distance_tolerance,
            )
            .min(linear_distance(-slow)),
            two_exponential_time(
                [(slow * slow_part).abs(), (fast * fast_part).abs()],
                rates,
                speed_tolerance,
            )
            .min(linear_speed(-slow)),
        );
    }
}
