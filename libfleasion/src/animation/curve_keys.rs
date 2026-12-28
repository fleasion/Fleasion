//! The keys of the curves in a CurveAnimation: reading and writing their
//! data, and what a curve gives between two keys

use std::collections::BTreeMap;
use std::ops::Bound;

use glam::DQuat;

use super::{bytes, children, name};
use crate::rbx::{Document, Instance};

/// How many curve ticks make a second
pub(super) const TICKS_PER_SECOND: f64 = 14400.;

/// How a curve goes from a key to the next, as its byte in `ValuesAndTimes`
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Interpolation {
    /// The key's value is held up to the next key
    Constant = 0,
    /// A line, or the shorter arc between two rotations
    Linear = 1,
    /// A Hermite spline between the keys' tangents
    Cubic = 2,
}

/// A key of a curve
#[derive(Clone, Copy, Debug)]
pub(super) struct Key<T> {
    pub(super) value: T,
    /// How the curve goes on from this key
    interpolation: Interpolation,
    /// The slope the curve arrives with, a second, or 0 if it isn't set
    left: f64,
    /// The slope the curve leaves with, a second, or 0 if it isn't set
    right: f64,
}

/// A curve's keys at their times, in ticks
pub(super) type Curve<T> = BTreeMap<u32, Key<T>>;

/// How a curve moves between two of its keys
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum Movement {
    /// It keeps its value
    Still,
    /// It keeps its value and jumps to another at its next key
    Held,
    /// It goes to its next value
    Moving,
}

/// A curve's keys, each at its tick with its value and how the curve goes on
pub(super) type Keyed<T> = Vec<(u32, T, Interpolation)>;

/// A time in seconds as curve ticks, clamped to the range of a `u32`
pub(super) fn ticks(seconds: f64) -> u32 {
    return (seconds * TICKS_PER_SECOND)
        .round()
        .clamp(0., f64::from(u32::MAX)) as u32;
}

/// Where a tick falls on a curve
pub(super) struct Place<'a, T> {
    /// The key at or before the tick, or the first key before it
    pub(super) key: &'a Key<T>,
    /// The key after the tick, unless the curve holds still there
    pub(super) next: Option<&'a Key<T>>,
    /// How far the tick is from the one key to the other, from 0 to 1
    alpha: f64,
    /// The time between the two keys, in seconds
    seconds: f64,
}

impl<'a, T> Place<'a, T> {
    /// The place of `tick`, or `None` on a curve without keys. Before the
    /// first key and after the last, that key holds
    pub(super) fn find(curve: &'a Curve<T>, tick: u32) -> Option<Self> {
        let before = curve.range(..=tick).next_back();
        let after = curve
            .range((Bound::Excluded(tick), Bound::Unbounded))
            .next();
        let (key, next, alpha, seconds) = match (before, after) {
            (Some((&start, key)), Some((&end, next))) => {
                let span = f64::from(end - start);
                let alpha = f64::from(tick - start) / span;
                (key, Some(next), alpha, span / TICKS_PER_SECOND)
            }
            (Some((_, key)), None) | (None, Some((_, key))) => (key, None, 0., 0.),
            (None, None) => return None,
        };
        return Some(Self {
            key,
            next,
            alpha,
            seconds,
        });
    }

    /// A number at this place, when it is `from` at the first key and `to`
    /// at the next, by the interpolation between them
    pub(super) fn between(&self, from: f64, to: f64) -> f64 {
        let (Some(next), alpha) = (self.next, self.alpha) else {
            return from;
        };
        return match self.key.interpolation {
            Interpolation::Constant => from,
            Interpolation::Linear => from + (to - from) * alpha,
            Interpolation::Cubic => {
                let (leaving, arriving) = (self.key.right * self.seconds, next.left * self.seconds);
                let rest = 1. - alpha;
                rest * rest * ((1. + 2. * alpha) * from + alpha * leaving)
                    + alpha * alpha * ((3. - 2. * alpha) * to - rest * arriving)
            }
        };
    }
}

/// The value of a number's curve at `tick`, or 0 without keys
pub(super) fn sample(curve: &Curve<f64>, tick: u32) -> f64 {
    let Some(place) = Place::find(curve, tick) else {
        return 0.;
    };
    let from = place.key.value;
    return place.between(from, place.next.map_or(from, |next| next.value));
}

/// How a curve moves from `tick` to its next key
pub(super) fn movement<T: PartialEq>(curve: &Curve<T>, tick: u32) -> Movement {
    let Some(place) = Place::find(curve, tick) else {
        return Movement::Still;
    };
    let Some(next) = place.next else {
        return Movement::Still;
    };
    let same = place.key.value == next.value;
    return match place.key.interpolation {
        Interpolation::Cubic if place.key.right != 0. || next.left != 0. => Movement::Moving,
        _ if same => Movement::Still,
        Interpolation::Constant => Movement::Held,
        _ => Movement::Moving,
    };
}

/// The X, Y and Z FloatCurves under a curve, by their names
pub(super) fn axis_curves(document: &Document, curve: &Instance) -> [Curve<f64>; 3] {
    let mut channels: [Curve<f64>; 3] = Default::default();
    for axis_curve in children(document, curve) {
        let axis = ["X", "Y", "Z"]
            .iter()
            .position(|axis| name(axis_curve).eq_ignore_ascii_case(axis));
        if let Some(axis) = axis
            && axis_curve.class_name == "FloatCurve"
            && channels[axis].is_empty()
        {
            channels[axis] = float_curve(axis_curve);
        }
    }
    return channels;
}

/// The keys of a FloatCurve. Each is 14 bytes: its interpolation, which of
/// its tangents are set, its value, and its left and right tangents
pub(super) fn float_curve(instance: &Instance) -> Curve<f64> {
    return curve_keys(instance, 14, |record| {
        let (kind, set) = (*record.first()?, *record.get(1)?);
        return Some((
            kind,
            [set & 1 != 0, set & 2 != 0],
            f64::from(float_at(record, 2)?),
        ));
    });
}

/// The keys of a RotationCurve. Each is 25 bytes: its interpolation in the
/// lowest two bits, with which of its tangents are set in the two above
/// them, its rotation as a quaternion, and its left and right tangents
pub(super) fn rotation_curve(instance: &Instance) -> Curve<DQuat> {
    return curve_keys(instance, 25, |record| {
        let kind = *record.first()?;
        let [x, y, z, w] = [1, 5, 9, 13].map(|offset| float_at(record, offset));
        let turn = DQuat::from_xyzw(f64::from(x?), f64::from(y?), f64::from(z?), f64::from(w?));
        let turn = if turn.length_squared() > 0. {
            turn.normalize()
        } else {
            DQuat::IDENTITY
        };
        return Some((kind & 3, [kind & 4 != 0, kind & 8 != 0], turn));
    });
}

/// The keys of a curve's `ValuesAndTimes`, or none if it is missing or
/// malformed. The data is a `u32` version and key count, then a record per
/// key, whose last eight bytes are its tangents, then a `u32` version and
/// count and a `u32` tick per key. `read` gives a record's interpolation,
/// whether its left and right tangents are set, and its value
fn curve_keys<T>(
    instance: &Instance,
    record_size: usize,
    read: impl Fn(&[u8]) -> Option<(u8, [bool; 2], T)>,
) -> Curve<T> {
    let Some(data) = bytes(instance, "ValuesAndTimes") else {
        return Curve::new();
    };
    let Some(key_count) = word_at(data, 4).map(|count| count as usize) else {
        return Curve::new();
    };
    let times_offset = key_count.saturating_mul(record_size).saturating_add(8);
    let Some(time_count) = word_at(data, times_offset.saturating_add(4)) else {
        return Curve::new();
    };

    // Pair each key's record with its tick, as far as both tables go
    let mut keys = Curve::new();
    for index in 0..key_count.min(time_count as usize) {
        let offset = 8 + index * record_size;
        let record = &data[offset..offset + record_size];
        let tick = word_at(data, times_offset + 8 + index * 4);
        let (Some((kind, [left_set, right_set], value)), Some(tick)) = (read(record), tick) else {
            return Curve::new();
        };

        // Roblox stores something for a tangent that isn't set, but plays 0
        let tangent = |set: bool, offset| {
            let slope = float_at(record, offset).filter(|_| set);
            return slope.map_or(0., f64::from);
        };
        let key = Key {
            value,
            interpolation: match kind {
                0 => Interpolation::Constant,
                2 => Interpolation::Cubic,
                _ => Interpolation::Linear,
            },
            left: tangent(left_set, record_size - 8),
            right: tangent(right_set, record_size - 4),
        };
        keys.insert(tick, key);
    }
    return keys;
}

/// The little-endian `f32` at a byte offset, if the data reaches it
fn float_at(data: &[u8], offset: usize) -> Option<f32> {
    return word_at(data, offset).map(f32::from_bits);
}

/// The little-endian `u32` at a byte offset, if the data reaches it
pub(super) fn word_at(data: &[u8], offset: usize) -> Option<u32> {
    let field = data.get(offset..offset.checked_add(4)?)?;
    return Some(u32::from_le_bytes(field.try_into().ok()?));
}

/// The `ValuesAndTimes` of a FloatCurve with these keys, whose values `value`
/// picks out, and no tangents
pub(super) fn encode_keys<T>(keys: &Keyed<T>, value: impl Fn(&T) -> f64) -> Vec<u8> {
    let count = keys.len() as u32;
    let mut out = Vec::with_capacity(16 + keys.len() * 18);
    out.extend(2u32.to_le_bytes());
    out.extend(count.to_le_bytes());
    for (_, key, interpolation) in keys {
        out.extend([*interpolation as u8, 0]);
        out.extend((value(key) as f32).to_le_bytes());
        out.extend([0; 8]);
    }
    out.extend(1u32.to_le_bytes());
    out.extend(count.to_le_bytes());
    for (tick, ..) in keys {
        out.extend(tick.to_le_bytes());
    }
    return out;
}
