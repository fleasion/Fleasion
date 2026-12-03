//! Numeric helpers for evaluating a spring and bounding when it settles

use super::EvaluationError;

/// `e^exponent`, failing where it overflows for a finite exponent
pub(crate) fn exp(exponent: f64) -> Result<f64, EvaluationError> {
    let value = exponent.exp();
    if value.is_infinite() && exponent.is_finite() {
        return Err(EvaluationError::ExpOverflow);
    }
    return Ok(value);
}

/// When `amplitude * e^(-rate * t)` falls to `tolerance`, or zero if it starts
/// below. NaN passes through
pub(crate) fn envelope_time(amplitude: f64, tolerance: f64, rate: f64) -> f64 {
    let time = (amplitude / tolerance).ln() / rate;
    if time < 0.0 {
        return 0.0;
    }
    return time;
}

/// When `a * e^(-ra * t) + b * e^(-rb * t)` falls to `tolerance`
///
/// Newton's method on the logarithm of the sum, which is convex and falling.
/// Starting below the root, where either term alone is above the tolerance,
/// every step stays below the root, so the result is checked at the end and
/// replaced by a looser bound if it has not reached the root
pub(crate) fn two_exponential_time(amplitudes: [f64; 2], rates: [f64; 2], tolerance: f64) -> f64 {
    let [a, b] = amplitudes;
    let [rate_a, rate_b] = rates;
    let terms = |time: f64| (a * (-rate_a * time).exp(), b * (-rate_b * time).exp());

    let mut time = envelope_time(a, tolerance, rate_a).max(envelope_time(b, tolerance, rate_b));
    for _ in 0..8 {
        let (term_a, term_b) = terms(time);
        let total = term_a + term_b;
        if total <= tolerance {
            break;
        }
        let slope = -(rate_a * term_a + rate_b * term_b) / total;
        time -= (total.ln() - tolerance.ln()) / slope;
    }

    // Newton only approaches the root from below. The caller's margin inside
    // the precision leaves far more room than this rounding allowance
    let (term_a, term_b) = terms(time);
    if term_a + term_b <= tolerance * (1.0 + 1e-9) {
        return time;
    }
    return envelope_time(a + b, tolerance, rate_a.min(rate_b));
}

/// When `(start + growth * t) * e^(-rate * t)` falls to `tolerance` for good
///
/// The curve rises to at most one peak and then falls. Past the peak,
/// `ln(start + growth * t) - rate * t - ln(tolerance)` is concave and falling,
/// so one Newton step from anywhere there lands past the root, and every later
/// step stays past it. The result is an upper bound even unconverged
pub(crate) fn linear_envelope_time(start: f64, growth: f64, tolerance: f64, rate: f64) -> f64 {
    if growth == 0.0 {
        return envelope_time(start, tolerance, rate);
    }

    // The slope is zero at the peak, which is at t = 0 if the curve only falls
    let mut peak_time = 1.0 / rate - start / growth;
    if peak_time < 0.0 {
        peak_time = 0.0;
    }
    let peak = (start + growth * peak_time) * (-rate * peak_time).exp();
    if peak < tolerance {
        return 0.0;
    }

    let gap = |time: f64| (start + growth * time).ln() - rate * time - tolerance.ln();
    let mut time = peak_time + 1.0 / rate;
    for _ in 0..8 {
        let slope = growth / (start + growth * time) - rate;
        time -= gap(time) / slope;
    }
    return time;
}
