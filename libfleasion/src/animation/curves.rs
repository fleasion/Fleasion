//! Converting between CurveAnimations, which key each pose axis on its own
//! curve, and KeyframeSequences, which pose every part at shared moments

use std::collections::{BTreeMap, BTreeSet};
use std::f64::consts::{FRAC_PI_2, PI, TAU};
use std::ops::Bound;

use glam::{DMat3, DQuat, DVec3};

use super::easing::Easing;
use super::{AnimationError, MAX_POSES, add, bytes, children, choice, name, number, of_class};
use crate::rbx::{Document, EnumValue, Instance, Referent, Variant};
use crate::transform::Transform;

/// How many curve ticks make a second
const TICKS_PER_SECOND: f64 = 14400.;

/// The most markers one MarkerCurve may hold
const MAX_MARKERS: u32 = 10_000;

/// How many keys a second stand in for a movement that a line between two
/// keys doesn't follow
pub(super) const BAKED_RATE: f64 = 30.;

/// The fewest keys such a movement gets, for the shape of a short one
pub(super) const MIN_BAKED_STEPS: f64 = 8.;

/// The most steps one easing between two poses is baked into
pub(super) const MAX_EASED_STEPS: f64 = 64.;

/// The most poses a document's keyframes hold once baking adds to them, about
/// five minutes of a whole R15 rig. Past it curves keep the keyframes they
/// have, so that a few keys at absurd times can't fill the memory
pub(super) const MAX_BAKED_POSES: usize = 150_000;

/// How far, in studs, radians or a facial control's value, a pose may stray
/// from the movement it belongs to before that is baked
const MAX_STUDS_ASTRAY: f64 = 0.01;
const MAX_RADIANS_ASTRAY: f64 = 0.0175;
const MAX_CONTROL_ASTRAY: f64 = 0.005;

/// The most pieces a turn between two poses is cut into, so that Euler angles
/// follow it
const MAX_TURN_PIECES: u32 = 32;

/// How far into a movement it is checked for straying. They don't divide it
/// evenly, as whole turns of a spinning part would then all look the same
pub(super) const CHECKED_MOMENTS: [f64; 3] = [0.23, 0.5, 0.71];

/// The axes of each `RotationOrder`, the outermost turn first
const ROTATION_ORDERS: [[usize; 3]; 6] = [
    [0, 1, 2],
    [0, 2, 1],
    [1, 2, 0],
    [1, 0, 2],
    [2, 0, 1],
    [2, 1, 0],
];

/// How a curve goes from a key to the next, as its byte in `ValuesAndTimes`
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Interpolation {
    /// The key's value is held up to the next key
    Constant = 0,
    /// A line, or the shorter arc between two rotations
    Linear = 1,
    /// A Hermite spline between the keys' tangents
    Cubic = 2,
}

/// A key of a curve
#[derive(Clone, Copy, Debug)]
struct Key<T> {
    value: T,
    /// How the curve goes on from this key
    interpolation: Interpolation,
    /// The slope the curve arrives with, a second, or 0 if it isn't set
    left: f64,
    /// The slope the curve leaves with, a second, or 0 if it isn't set
    right: f64,
}

/// A curve's keys at their times, in ticks
type Curve<T> = BTreeMap<u32, Key<T>>;

/// How a curve moves between two of its keys
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Movement {
    /// It keeps its value
    Still,
    /// It keeps its value and jumps to another at its next key
    Held,
    /// It goes to its next value
    Moving,
}

/// The rotation curves of a part
enum Rotation {
    /// Angles about X, Y and Z, and the order they turn the part in
    Euler {
        channels: [Curve<f64>; 3],
        order: [usize; 3],
    },
    /// Whole rotations
    Turns(Curve<DQuat>),
}

impl Rotation {
    /// The rotation an EulerRotationCurve or RotationCurve holds, or `None`
    /// for another instance
    fn read(document: &Document, curve: &Instance) -> Option<Self> {
        return match curve.class_name.as_str() {
            "EulerRotationCurve" => {
                let order = usize::try_from(choice(curve, "RotationOrder")).unwrap_or_default();
                Some(Self::Euler {
                    channels: axis_curves(document, curve),
                    order: ROTATION_ORDERS
                        .get(order)
                        .copied()
                        .unwrap_or(ROTATION_ORDERS[0]),
                })
            }
            "RotationCurve" => Some(Self::Turns(rotation_curve(curve))),
            _ => None,
        };
    }

    /// Whether no curve has a key
    fn is_empty(&self) -> bool {
        return match self {
            Self::Euler { channels, .. } => channels.iter().all(Curve::is_empty),
            Self::Turns(keys) => keys.is_empty(),
        };
    }

    /// Adds every tick a curve has a key at
    fn collect_ticks(&self, ticks: &mut BTreeSet<u32>) {
        match self {
            Self::Euler { channels, .. } => ticks.extend(channels.iter().flat_map(Curve::keys)),
            Self::Turns(keys) => ticks.extend(keys.keys()),
        }
    }

    /// The rotation at `tick`. An axis without keys doesn't turn
    fn at(&self, tick: u32) -> DMat3 {
        match self {
            Self::Euler { channels, order } => {
                let turn = |axis: usize| {
                    let angle = sample(&channels[axis], tick);
                    return match axis {
                        0 => DMat3::from_rotation_x(angle),
                        1 => DMat3::from_rotation_y(angle),
                        _ => DMat3::from_rotation_z(angle),
                    };
                };
                return turn(order[0]) * turn(order[1]) * turn(order[2]);
            }
            Self::Turns(keys) => {
                let Some(place) = Place::find(keys, tick) else {
                    return DMat3::IDENTITY;
                };
                let turn = match place.next {
                    Some(next) => {
                        // A cubic turn is the same arc at another pace
                        place.key.value.slerp(next.value, place.between(0., 1.))
                    }
                    None => place.key.value,
                };
                return DMat3::from_quat(turn);
            }
        }
    }

    /// How the curves move from `tick` on
    fn movements(&self, tick: u32) -> Vec<Movement> {
        return match self {
            Self::Euler { channels, .. } => channels
                .iter()
                .map(|channel| movement(channel, tick))
                .collect(),
            Self::Turns(keys) => vec![movement(keys, tick)],
        };
    }

    /// How far the curves turn between two ticks, in radians, counting each
    /// whole turn. The arc between two whole rotations has none
    fn turned(&self, start: u32, end: u32) -> f64 {
        return match self {
            Self::Euler { channels, .. } => channels
                .iter()
                .map(|channel| (sample(channel, end) - sample(channel, start)).abs())
                .sum(),
            Self::Turns(_) => 0.,
        };
    }
}

/// A node of a CurveAnimation's tree that becomes a pose in each keyframe
enum Track {
    /// A body part: the position and rotation curves of its folder, and the
    /// parts under it
    Part {
        /// The part's name
        name: String,
        /// The X, Y and Z position curves
        position: [Curve<f64>; 3],
        rotation: Rotation,
        /// The parts attached under this one
        children: Vec<Track>,
    },
    /// The `FaceControls` folder of a dynamic head
    FaceControls {
        /// One track per facial control
        children: Vec<Track>,
    },
    /// The curve of one facial control, such as `JawDrop`
    FaceControl {
        /// The control's name
        name: String,
        /// The control's value over time
        keys: Curve<f64>,
    },
}

impl Track {
    /// The track an instance under a CurveAnimation stands for: a part's
    /// folder, the `FaceControls` folder, or a curve inside it. `None` for
    /// anything else
    fn read(document: &Document, instance: &Instance, parent_name: &str) -> Option<Self> {
        let instance_name = name(instance);
        if instance.class_name == "FloatCurve" && parent_name == "FaceControls" {
            return Some(Self::FaceControl {
                name: instance_name.to_owned(),
                keys: float_curve(instance),
            });
        }
        if instance.class_name != "Folder" {
            return None;
        }

        let child_tracks = children(document, instance)
            .filter_map(|child| Self::read(document, child, instance_name))
            .collect();
        if instance_name == "FaceControls" {
            return Some(Self::FaceControls {
                children: child_tracks,
            });
        }

        // The first curves with keys count, should there be several
        let mut position: [Curve<f64>; 3] = Default::default();
        let mut rotation: Option<Rotation> = None;
        for curve in children(document, instance) {
            if curve.class_name == "Vector3Curve" {
                for (axis, keys) in position.iter_mut().zip(axis_curves(document, curve)) {
                    if axis.is_empty() {
                        *axis = keys;
                    }
                }
            } else if rotation.as_ref().is_none_or(Rotation::is_empty)
                && let Some(read) = Rotation::read(document, curve)
            {
                rotation = Some(read);
            }
        }
        return Some(Self::Part {
            name: instance_name.to_owned(),
            position,
            rotation: rotation.unwrap_or(Rotation::Turns(Curve::new())),
            children: child_tracks,
        });
    }

    /// Whether the track itself has a key
    fn is_keyed(&self) -> bool {
        return match self {
            Self::Part {
                position, rotation, ..
            } => !rotation.is_empty() || position.iter().any(|axis| !axis.is_empty()),
            Self::FaceControls { .. } => false,
            Self::FaceControl { keys, .. } => !keys.is_empty(),
        };
    }

    /// The tracks under this one
    fn children(&self) -> &[Self] {
        return match self {
            Self::Part { children, .. } | Self::FaceControls { children } => children,
            Self::FaceControl { .. } => &[],
        };
    }

    /// How many poses this track and those under it add to a keyframe
    fn count(&self) -> usize {
        return 1 + self.children().iter().map(Self::count).sum::<usize>();
    }

    /// Adds the name of each part with a key, from this track down
    fn collect_posed_parts(&self, parts: &mut BTreeSet<String>) {
        if let Self::Part { name, .. } = self
            && self.is_keyed()
            && !name.is_empty()
        {
            parts.insert(name.clone());
        }
        for child in self.children() {
            child.collect_posed_parts(parts);
        }
    }

    /// Adds every tick this track or a track under it has a key at
    fn collect_ticks(&self, ticks: &mut BTreeSet<u32>) {
        match self {
            Self::Part {
                position,
                rotation,
                children,
                ..
            } => {
                ticks.extend(position.iter().flat_map(Curve::keys));
                rotation.collect_ticks(ticks);
                for child in children {
                    child.collect_ticks(ticks);
                }
            }
            Self::FaceControls { children } => {
                for child in children {
                    child.collect_ticks(ticks);
                }
            }
            Self::FaceControl { keys, .. } => ticks.extend(keys.keys()),
        }
    }

    /// How many pieces the time between two ticks next to each other must be
    /// cut into for poses to follow this track and those under it, 1 if they
    /// do as it is, and whether a curve jumps at its end
    fn pieces(&self, start: u32, end: u32) -> (f64, bool) {
        let (movements, turned, strays, children) = match self {
            Self::Part {
                position,
                rotation,
                children,
                ..
            } => {
                let pose = |tick| pose_at(position, rotation, tick);
                let strays = strays(start, end, |tick, alpha| {
                    return is_astray(&pose(tick), &pose(start).lerp(&pose(end), alpha));
                });
                (
                    movements(position, rotation, start),
                    rotation.turned(start, end),
                    strays,
                    children.as_slice(),
                )
            }
            Self::FaceControls { children } => (Vec::new(), 0., false, children.as_slice()),
            Self::FaceControl { keys, .. } => {
                let (from, to) = (sample(keys, start), sample(keys, end));
                let strays = strays(start, end, |tick, alpha| {
                    let line = from + (to - from) * alpha;
                    return (sample(keys, tick) - line).abs() > MAX_CONTROL_ASTRAY;
                });
                (vec![movement(keys, start)], 0., strays, &[][..])
            }
        };

        // A pose can hold as a whole, but not on some of its axes
        let jumps = movements.contains(&Movement::Held) && movements.contains(&Movement::Moving);
        let mut pieces = 1f64;
        if strays && movements.contains(&Movement::Moving) {
            let seconds = f64::from(end - start) / TICKS_PER_SECOND;
            pieces = (seconds * BAKED_RATE)
                .max(turned / FRAC_PI_2)
                .max(MIN_BAKED_STEPS)
                .ceil();
        }
        return children
            .iter()
            .map(|child| child.pieces(start, end))
            .fold((pieces, jumps), |(most, any), (child_pieces, child)| {
                (most.max(child_pieces), any || child)
            });
    }

    /// Adds this track's pose at `tick` under `parent`, with the poses of
    /// the tracks under it. Each axis is interpolated on its own, as Roblox
    /// plays curves. A track with no keys at all gets weight 0
    fn add_pose(
        &self,
        document: &mut Document,
        parent: Referent,
        tick: u32,
    ) -> Result<(), AnimationError> {
        let (referent, children) = match self {
            Self::Part {
                name,
                position,
                rotation,
                children,
            } => {
                let [style, direction] =
                    easing(movements(position, rotation, tick).into_iter().max());
                let properties = [
                    ("Name", Variant::String(name.clone())),
                    ("Weight", weight(self.is_keyed())),
                    ("CFrame", pose_at(position, rotation, tick).into()),
                    style,
                    direction,
                ];
                (add(document, "Pose", Some(parent), properties)?, children)
            }
            Self::FaceControls { children } => {
                let properties = [("Name", Variant::String("FaceControls".to_owned()))];
                (add(document, "Folder", Some(parent), properties)?, children)
            }
            Self::FaceControl { name, keys } => {
                let [style, direction] = easing(Some(movement(keys, tick)));
                let properties = [
                    ("Name", Variant::String(name.clone())),
                    ("Weight", weight(!keys.is_empty())),
                    ("Value", Variant::Float64(sample(keys, tick))),
                    style,
                    direction,
                ];
                add(document, "NumberPose", Some(parent), properties)?;
                return Ok(());
            }
        };

        for child in children {
            child.add_pose(document, referent, tick)?;
        }
        return Ok(());
    }
}

/// How each of a part's curves moves from `tick` on
fn movements(position: &[Curve<f64>; 3], rotation: &Rotation, tick: u32) -> Vec<Movement> {
    let mut movements = rotation.movements(tick);
    movements.extend(position.iter().map(|channel| movement(channel, tick)));
    return movements;
}

/// The pose a part's curves give it at `tick`
fn pose_at(position: &[Curve<f64>; 3], rotation: &Rotation, tick: u32) -> Transform {
    return Transform {
        position: DVec3::from_array(position.each_ref().map(|channel| sample(channel, tick))),
        rotation: rotation.at(tick),
    };
}

/// Whether two poses are too far apart for one to stand in for the other
pub(super) fn is_astray(pose: &Transform, other: &Transform) -> bool {
    let [turn, other_turn] = [pose, other].map(|pose| DQuat::from_mat3(&pose.rotation));
    return pose.position.distance(other.position) > MAX_STUDS_ASTRAY
        || turn.angle_between(other_turn) > MAX_RADIANS_ASTRAY;
}

/// Whether what a curve gives strays from a line between two ticks
fn strays(start: u32, end: u32, strays_at: impl Fn(u32, f64) -> bool) -> bool {
    let span = f64::from(end - start);
    return CHECKED_MOMENTS.into_iter().any(|part| {
        let ticks = (span * part).round();
        return ticks > 0. && strays_at(start + ticks as u32, ticks / span);
    });
}

/// The `EasingStyle` and `EasingDirection` of a pose that moves this way:
/// Constant and Out, which hold it, or Linear
fn easing(movement: Option<Movement>) -> [(&'static str, Variant); 2] {
    let value = u32::from(movement == Some(Movement::Held));
    return ["EasingStyle", "EasingDirection"]
        .map(|property| (property, Variant::Enum(EnumValue { value })));
}

/// Adds ticks between those of the keys, up to `most` in all, so that lines
/// between the poses at them all follow the curves
fn bake(tracks: &[Track], ticks: &mut BTreeSet<u32>, most: usize) {
    let keyed: Vec<u32> = ticks.iter().copied().collect();
    for pair in keyed.windows(2) {
        let (start, end) = (pair[0], pair[1]);
        let (pieces, jumps) = tracks
            .iter()
            .map(|track| track.pieces(start, end))
            .fold((1f64, false), |(most, any), (pieces, jumps)| {
                (most.max(pieces), any || jumps)
            });

        // The last moment before a jump ends what moves beside it
        if jumps && ticks.len() < most {
            ticks.insert(end - 1);
        }
        let span = f64::from(end - start);
        let pieces = pieces.min(span) as u32;
        for piece in 1..pieces {
            if ticks.len() >= most {
                return;
            }
            let into = span * f64::from(piece) / f64::from(pieces);
            ticks.insert(start + into.round() as u32);
        }
    }
}

/// The tracks at the top of a CurveAnimation's tree
fn tracks(document: &Document, curve_animation: &Instance) -> Vec<Track> {
    return children(document, curve_animation)
        .filter_map(|child| Track::read(document, child, name(curve_animation)))
        .collect();
}

/// The names of the parts a document's CurveAnimations have keys for
pub(super) fn posed_parts(document: &Document) -> BTreeSet<String> {
    let mut parts = BTreeSet::new();
    for curve_animation in document
        .instances()
        .filter(|instance| instance.class_name == "CurveAnimation")
    {
        for track in tracks(document, curve_animation) {
            track.collect_posed_parts(&mut parts);
        }
    }
    return parts;
}

/// Replaces every CurveAnimation in the document with a KeyframeSequence
/// that has a keyframe at each tick any curve has a key at, and between them
/// where poses need more to follow the curves. Fails if that takes more than
/// [`MAX_POSES`] poses
pub(super) fn to_keyframes(document: &mut Document) -> Result<(), AnimationError> {
    let mut pose_count = 0;
    for referent in of_class(document, "CurveAnimation") {
        let Some(curve_animation) = document.get(referent) else {
            continue;
        };
        let parent = curve_animation.parent();

        // Read the whole curve tree before the document changes
        let tracks = tracks(document, curve_animation);
        let markers = markers(document, referent);
        let mut pose_ticks = BTreeSet::new();
        for track in &tracks {
            track.collect_ticks(&mut pose_ticks);
        }
        let tracks_count: usize = tracks.iter().map(Track::count).sum();
        if pose_count + pose_ticks.len() * tracks_count > MAX_POSES {
            return Err(AnimationError::TooLarge);
        }
        let most = MAX_BAKED_POSES.saturating_sub(pose_count) / tracks_count.max(1);
        bake(&tracks, &mut pose_ticks, most);
        pose_count += pose_ticks.len() * tracks_count;

        let properties = [
            ("Name", Variant::String(name(curve_animation).to_owned())),
            (
                "Loop",
                copied(curve_animation, "Loop", Variant::Bool(false)),
            ),
            (
                "Priority",
                copied(
                    curve_animation,
                    "Priority",
                    Variant::Enum(EnumValue { value: 2 }),
                ),
            ),
        ];
        let sequence = add(document, "KeyframeSequence", parent, properties)?;

        // Markers can fall between keys, and get keyframes of their own
        let ticks: BTreeSet<u32> = pose_ticks
            .iter()
            .copied()
            .chain(markers.iter().map(|marker| marker.tick))
            .collect();
        for tick in ticks {
            let properties = [
                ("Name", Variant::String("Keyframe".to_owned())),
                (
                    "Time",
                    Variant::Float32((f64::from(tick) / TICKS_PER_SECOND) as f32),
                ),
            ];
            let keyframe = add(document, "Keyframe", Some(sequence), properties)?;
            if pose_ticks.contains(&tick) {
                for track in &tracks {
                    track.add_pose(document, keyframe, tick)?;
                }
            }
            for marker in markers.iter().filter(|marker| marker.tick == tick) {
                let properties = [
                    ("Name", Variant::String(marker.name.clone())),
                    ("Value", Variant::String(marker.value.clone())),
                ];
                add(document, "KeyframeMarker", Some(keyframe), properties)?;
            }
        }
        document.remove(referent);
    }
    return Ok(());
}

/// Replaces every KeyframeSequence in the document with a CurveAnimation
///
/// Every part a keyframe poses gets a folder with position and Euler
/// rotation curves, keyed at each keyframe that poses it with weight and
/// where its easing needs more, in the tree the keyframes' poses make
/// together. The facial controls of a dynamic head get FloatCurves in its
/// `FaceControls` folder, and the keyframes' markers become a MarkerCurve
/// per event name.
pub(super) fn to_curves(document: &mut Document) -> Result<(), AnimationError> {
    for referent in of_class(document, "KeyframeSequence") {
        let Some(sequence) = document.get(referent) else {
            continue;
        };
        let parent = sequence.parent();
        let mut keyframes: Vec<&Instance> = children(document, sequence)
            .filter(|child| child.class_name == "Keyframe")
            .collect();
        if keyframes.is_empty() {
            continue;
        }
        keyframes.sort_by(|left, right| {
            let time = |keyframe| number(keyframe, "Time").unwrap_or_default();
            return time(left).total_cmp(&time(right));
        });

        // Every keyframe adds what it poses to one tree, and its markers to their events
        let mut tree = Bone::default();
        let mut keys = Keys::default();
        let mut events: BTreeMap<String, Vec<(f64, String)>> = BTreeMap::new();
        for keyframe in &keyframes {
            let time = number(keyframe, "Time").unwrap_or_default();
            tree.merge(document, keyframe, time, &mut keys);
            for marker in children(document, keyframe) {
                if marker.class_name == "KeyframeMarker" {
                    let value = match marker.properties.get("Value") {
                        Some(Variant::String(value)) => value.clone(),
                        _ => String::new(),
                    };
                    events
                        .entry(name(marker).to_owned())
                        .or_default()
                        .push((time, value));
                }
            }
        }
        let times: Vec<f64> = keyframes
            .iter()
            .map(|keyframe| number(keyframe, "Time").unwrap_or_default())
            .collect();

        let properties = [
            (
                "Name",
                copied(sequence, "Name", Variant::String("Animation".to_owned())),
            ),
            ("Loop", copied(sequence, "Loop", Variant::Bool(false))),
            (
                "Priority",
                copied(sequence, "Priority", Variant::Enum(EnumValue { value: 3 })),
            ),
        ];
        let curve_animation = add(document, "CurveAnimation", parent, properties)?;
        tree.add_contents(document, curve_animation, &keys, &times)?;
        for (event, markers) in &events {
            let properties = [
                ("Name", Variant::String(event.clone())),
                ("Markers", Variant::BinaryString(encode_markers(markers))),
            ];
            add(document, "MarkerCurve", Some(curve_animation), properties)?;
        }
        document.remove(referent);
    }
    return Ok(());
}

/// The keys of a KeyframeSequence, gathered for its curves
#[derive(Default)]
struct Keys {
    /// Each part's pose at each keyframe that poses it with weight, by part name
    parts: BTreeMap<String, Vec<(f64, Transform, Easing)>>,
    /// Each facial control's value at each keyframe that sets it with weight,
    /// by control name
    controls: BTreeMap<String, Vec<(f64, f64, Easing)>>,
}

/// A part in the keyframes' pose tree, with the parts attached under it and
/// the facial controls posed in its `FaceControls` folder. The tree's root
/// is nameless and stands for the keyframes themselves
#[derive(Default)]
struct Bone {
    /// The part's name
    name: String,
    /// The parts attached under this one, in the order keyframes first pose them
    children: Vec<Bone>,
    /// The facial controls under this part, in the order keyframes first set them
    face_controls: Vec<String>,
}

impl Bone {
    /// Adds what an instance, a keyframe or a Pose, poses under it to the
    /// tree, and the keys it has at `time`
    fn merge(&mut self, document: &Document, instance: &Instance, time: f64, keys: &mut Keys) {
        for child in children(document, instance) {
            let child_name = name(child);
            if child.class_name == "Pose" && !child_name.is_empty() {
                if posed(child) {
                    let frame = match child.properties.get("CFrame") {
                        Some(Variant::CFrame(frame)) => Transform::from(frame),
                        _ => Transform::IDENTITY,
                    };
                    keys.parts.entry(child_name.to_owned()).or_default().push((
                        time,
                        frame,
                        Easing::read(child),
                    ));
                }
                let index = match self
                    .children
                    .iter()
                    .position(|bone| bone.name == child_name)
                {
                    Some(index) => index,
                    None => {
                        self.children.push(Self {
                            name: child_name.to_owned(),
                            ..Self::default()
                        });
                        self.children.len() - 1
                    }
                };
                self.children[index].merge(document, child, time, keys);
            } else if child.class_name == "Folder" && child_name == "FaceControls" {
                for control in children(document, child) {
                    let control_name = name(control);
                    if control.class_name != "NumberPose" || control_name.is_empty() {
                        continue;
                    }
                    if !self.face_controls.iter().any(|known| known == control_name) {
                        self.face_controls.push(control_name.to_owned());
                    }
                    if posed(control) {
                        let value = number(control, "Value").unwrap_or_default();
                        keys.controls
                            .entry(control_name.to_owned())
                            .or_default()
                            .push((time, value, Easing::read(control)));
                    }
                }
            }
        }
    }

    /// Adds the folders of the parts under this one and the curves of its
    /// facial controls under `parent`
    fn add_contents(
        &self,
        document: &mut Document,
        parent: Referent,
        keys: &Keys,
        times: &[f64],
    ) -> Result<(), AnimationError> {
        if !self.face_controls.is_empty() {
            let folder = add(
                document,
                "Folder",
                Some(parent),
                [("Name", Variant::String("FaceControls".to_owned()))],
            )?;
            for control in &self.face_controls {
                let control_keys = keys.controls.get(control).map_or(&[][..], Vec::as_slice);
                let control_keys =
                    eased(control_keys, |from, to, alpha| from + (to - from) * alpha);
                let properties = [
                    ("Name", Variant::String(control.clone())),
                    (
                        "ValuesAndTimes",
                        Variant::BinaryString(encode_keys(&control_keys, |value| *value)),
                    ),
                ];
                add(document, "FloatCurve", Some(folder), properties)?;
            }
        }
        for child in &self.children {
            child.add_folder(document, parent, keys, times)?;
        }
        return Ok(());
    }

    /// Adds the bone's folder under `parent`, with its position and rotation
    /// curves and what is under it. A bone no keyframe poses holds the
    /// identity at every time
    fn add_folder(
        &self,
        document: &mut Document,
        parent: Referent,
        keys: &Keys,
        times: &[f64],
    ) -> Result<(), AnimationError> {
        let bone_keys = match keys.parts.get(&self.name) {
            Some(bone_keys) => eased(bone_keys, Transform::lerp),
            None => times
                .iter()
                .map(|&time| (ticks(time), Transform::IDENTITY, Interpolation::Linear))
                .collect(),
        };
        let mut angles = [0.; 3];
        let mut positions = Vec::with_capacity(bone_keys.len());
        let mut rotations = Vec::with_capacity(bone_keys.len());
        for (index, (tick, pose, interpolation)) in bone_keys.iter().enumerate() {
            angles = nearest_angles(pose, angles);
            positions.push((*tick, pose.position.to_array(), *interpolation));
            rotations.push((*tick, angles, *interpolation));

            // Angles that each go in a line don't turn along the arc between
            // two poses, so they need keys on it
            if let Some((next_tick, next, _)) = bone_keys.get(index + 1)
                && *interpolation == Interpolation::Linear
            {
                let span = next_tick.saturating_sub(*tick);
                for alpha in arc_keys(pose, next, angles, span) {
                    angles = nearest_angles(&pose.lerp(next, alpha), angles);
                    let into = (f64::from(span) * alpha).round() as u32;
                    rotations.push((*tick + into, angles, Interpolation::Linear));
                }
            }
        }

        let folder = add(
            document,
            "Folder",
            Some(parent),
            [("Name", Variant::String(self.name.clone()))],
        )?;

        // Position axes, then rotation axes in Roblox's XYZ order
        let position = add(
            document,
            "Vector3Curve",
            Some(folder),
            [("Name", Variant::String("Position".to_owned()))],
        )?;
        add_axis_curves(document, position, &positions)?;
        let rotation = add(
            document,
            "EulerRotationCurve",
            Some(folder),
            [
                ("Name", Variant::String("Rotation".to_owned())),
                ("RotationOrder", Variant::Enum(EnumValue { value: 0 })),
            ],
        )?;
        add_axis_curves(document, rotation, &rotations)?;
        return self.add_contents(document, folder, keys, times);
    }
}

/// Whether a Pose or NumberPose has weight, which a missing weight counts as
fn posed(pose: &Instance) -> bool {
    return number(pose, "Weight").unwrap_or(1.) > 0.;
}

/// A curve's keys, each at its tick with its value and how the curve goes on
type Keyed<T> = Vec<(u32, T, Interpolation)>;

/// Keys for poses or values at their times in seconds, with more between
/// them where the easing of one doesn't go in a line. `lerp` gives the value
/// some way from one to another
fn eased<T: Copy>(keys: &[(f64, T, Easing)], lerp: impl Fn(&T, &T, f64) -> T) -> Keyed<T> {
    let mut curve = Vec::with_capacity(keys.len());
    for (index, &(time, value, easing)) in keys.iter().enumerate() {
        let start = ticks(time);
        let next = keys
            .get(index + 1)
            .map(|&(next_time, next, _)| (ticks(next_time), next));
        let Some((end, next)) = next.filter(|_| !easing.is_linear()) else {
            curve.push((start, value, Interpolation::Linear));
            continue;
        };
        let span = f64::from(end.saturating_sub(start));

        // A pose held up to some moment, and the next held from there on
        if let Some(step) = easing.step() {
            curve.push((start, value, Interpolation::Constant));
            let change = start.saturating_add(((span * step) as u32).max(1));
            if change < end {
                curve.push((change, next, Interpolation::Constant));
            }
            continue;
        }

        curve.push((start, value, Interpolation::Linear));
        let steps = (span / TICKS_PER_SECOND * BAKED_RATE)
            .ceil()
            .clamp(MIN_BAKED_STEPS, MAX_EASED_STEPS)
            .min(span) as u32;
        for step in 1..steps {
            let into = (span * f64::from(step) / f64::from(steps)).round();
            let between = lerp(&value, &next, easing.progress(into / span));
            curve.push((start + into as u32, between, Interpolation::Linear));
        }
    }
    return curve;
}

/// How far between two poses `span` ticks apart, from 0 to 1, their angles
/// need keys to follow the arc from the one to the other. `angles` are the
/// first pose's
fn arc_keys(
    from: &Transform,
    to: &Transform,
    angles: [f64; 3],
    span: u32,
) -> impl Iterator<Item = f64> {
    let turned = |alpha: f64| Transform {
        position: DVec3::ZERO,
        ..from.lerp(to, alpha)
    };
    let strays = |pieces: u32| {
        let size = f64::from(pieces).recip();
        let mut start = angles;
        return (0..pieces).any(|piece| {
            let begin = f64::from(piece) * size;
            let end = nearest_angles(&turned(begin + size), start);
            let astray = CHECKED_MOMENTS.into_iter().any(|part| {
                let line = [0, 1, 2].map(|axis| start[axis] + (end[axis] - start[axis]) * part);
                let line = Transform::from_euler_xyz(DVec3::ZERO, line);
                return is_astray(&turned(begin + size * part), &line);
            });
            start = end;
            return astray;
        });
    };

    let mut pieces = 1;
    while pieces < MAX_TURN_PIECES && pieces * 2 <= span && strays(pieces) {
        pieces *= 2;
    }
    return (1..pieces).map(move |piece| f64::from(piece) / f64::from(pieces));
}

/// The XYZ Euler angles of a pose that are nearest to `previous`. Angles a
/// whole turn apart give the same rotation, but a curve between them turns
/// all the way round
pub(super) fn nearest_angles(pose: &Transform, previous: [f64; 3]) -> [f64; 3] {
    let [x, y, z] = pose.euler_xyz();
    let candidates = if y.cos().abs() > 1e-6 {
        [[x, y, z], [x + PI, PI - y, z + PI]]
    } else {
        // With Y at a right angle, X and Z turn about one axis, so Z stays
        // where it was and X makes up the rest
        let outer = x - previous[2] * y.signum();
        [[outer, y, previous[2]]; 2]
    };

    let nearest = candidates.map(|candidate| {
        let mut angles = candidate;
        for (angle, previous) in angles.iter_mut().zip(previous) {
            *angle += ((previous - *angle) / TAU).round() * TAU;
        }
        return angles;
    });
    let distance = |angles: &[f64; 3]| -> f64 {
        return angles
            .iter()
            .zip(previous)
            .map(|(angle, previous)| (angle - previous).abs())
            .sum();
    };
    let [first, second] = nearest;
    return if distance(&second) < distance(&first) {
        second
    } else {
        first
    };
}

/// Adds FloatCurves named X, Y and Z under `parent`, keying each axis of
/// `keys`
fn add_axis_curves(
    document: &mut Document,
    parent: Referent,
    keys: &Keyed<[f64; 3]>,
) -> Result<(), AnimationError> {
    for (axis, axis_name) in ["X", "Y", "Z"].into_iter().enumerate() {
        let properties = [
            ("Name", Variant::String(axis_name.to_owned())),
            (
                "ValuesAndTimes",
                Variant::BinaryString(encode_keys(keys, |value| value[axis])),
            ),
        ];
        add(document, "FloatCurve", Some(parent), properties)?;
    }
    return Ok(());
}

/// A pose's `Weight`: full if it is posed, none if it isn't
fn weight(posed: bool) -> Variant {
    return Variant::Float32(if posed { 1. } else { 0. });
}

/// A property's value, or `default` if the instance doesn't have it
fn copied(instance: &Instance, property: &str, default: Variant) -> Variant {
    return instance
        .properties
        .get(property)
        .cloned()
        .unwrap_or(default);
}

/// Where a tick falls on a curve
struct Place<'a, T> {
    /// The key at or before the tick, or the first key before it
    key: &'a Key<T>,
    /// The key after the tick, unless the curve holds still there
    next: Option<&'a Key<T>>,
    /// How far the tick is from the one key to the other, from 0 to 1
    alpha: f64,
    /// The time between the two keys, in seconds
    seconds: f64,
}

impl<'a, T> Place<'a, T> {
    /// The place of `tick`, or `None` on a curve without keys. Before the
    /// first key and after the last, that key holds
    fn find(curve: &'a Curve<T>, tick: u32) -> Option<Self> {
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
    fn between(&self, from: f64, to: f64) -> f64 {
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
fn sample(curve: &Curve<f64>, tick: u32) -> f64 {
    let Some(place) = Place::find(curve, tick) else {
        return 0.;
    };
    let from = place.key.value;
    return place.between(from, place.next.map_or(from, |next| next.value));
}

/// How a curve moves from `tick` to its next key
fn movement<T: PartialEq>(curve: &Curve<T>, tick: u32) -> Movement {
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
fn axis_curves(document: &Document, curve: &Instance) -> [Curve<f64>; 3] {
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
fn float_curve(instance: &Instance) -> Curve<f64> {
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
fn rotation_curve(instance: &Instance) -> Curve<DQuat> {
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
fn word_at(data: &[u8], offset: usize) -> Option<u32> {
    let field = data.get(offset..offset.checked_add(4)?)?;
    return Some(u32::from_le_bytes(field.try_into().ok()?));
}

/// The `ValuesAndTimes` of a FloatCurve with these keys, whose values `value`
/// picks out, and no tangents
fn encode_keys<T>(keys: &Keyed<T>, value: impl Fn(&T) -> f64) -> Vec<u8> {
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

/// The `Markers` of a MarkerCurve with these events, each its time in
/// seconds and its value, in the layout [`markers`] reads
fn encode_markers(markers: &[(f64, String)]) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend((markers.len() as u32).to_le_bytes());
    for (time, value) in markers {
        out.extend((*time as f32).to_le_bytes());
        out.extend((value.len() as u32).to_le_bytes());
        out.extend(value.as_bytes());
    }
    return out;
}

/// A time in seconds as curve ticks, clamped to the range of a `u32`
fn ticks(seconds: f64) -> u32 {
    return (seconds * TICKS_PER_SECOND)
        .round()
        .clamp(0., f64::from(u32::MAX)) as u32;
}

/// One named event of a MarkerCurve
struct Marker {
    /// When the event fires, in curve ticks
    tick: u32,
    /// The MarkerCurve's name, which names the event
    name: String,
    /// The event's parameter
    value: String,
}

/// The markers of every MarkerCurve under an instance. Each curve's
/// `Markers` data is a `u32` count, then per marker an `f32` time in
/// seconds and a `u32`-length string. A truncated list keeps the markers
/// read before the cut
fn markers(document: &Document, root: Referent) -> Vec<Marker> {
    let mut markers = Vec::new();
    for referent in document.descendants(root) {
        let Some(curve) = document.get(referent) else {
            continue;
        };
        if curve.class_name != "MarkerCurve" {
            continue;
        }
        let Some(data) = bytes(curve, "Markers") else {
            continue;
        };

        let Some(count) = word_at(data, 0).filter(|&count| count <= MAX_MARKERS) else {
            continue;
        };
        let mut offset = 4;
        for _ in 0..count {
            let time = word_at(data, offset).map(f32::from_bits);
            let length = word_at(data, offset + 4).map(|length| length as usize);
            let (Some(time), Some(length)) = (time, length) else {
                break;
            };
            let Some(value) = data.get(offset + 8..(offset + 8).saturating_add(length)) else {
                break;
            };
            offset += 8 + length;
            markers.push(Marker {
                tick: ticks(f64::from(time)),
                name: name(curve).to_owned(),
                value: String::from_utf8_lossy(value).into_owned(),
            });
        }
    }
    return markers;
}
