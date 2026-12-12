//! Converting between CurveAnimations, which key each pose axis on its own
//! curve, and KeyframeSequences, which pose every part at shared moments

use std::collections::{BTreeMap, BTreeSet};
use std::ops::Bound;

use glam::DVec3;

use super::{AnimationError, add, bytes, children, name, number, of_class};
use crate::rbx::{Document, EnumValue, Instance, Referent, Variant};
use crate::transform::Transform;

/// How many curve ticks make a second
const TICKS_PER_SECOND: f64 = 14400.;

/// The most markers one MarkerCurve may hold
const MAX_MARKERS: u32 = 10_000;

/// The keys of one FloatCurve: its value at each time, in ticks
type Channel = BTreeMap<u32, f64>;

/// A node of a CurveAnimation's tree that becomes a pose in each keyframe
enum Track {
    /// A body part: the position and rotation curves of its folder, and the
    /// parts under it
    Part {
        /// The part's name
        name: String,
        /// The X, Y and Z position curves, then the X, Y and Z rotation curves
        channels: [Channel; 6],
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
        keys: Channel,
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

        // The Vector3Curve holds the position axes and the
        // EulerRotationCurve the rotation axes, each a FloatCurve named for
        // its axis
        let mut channels: [Channel; 6] = Default::default();
        for curve in children(document, instance) {
            let offset = match curve.class_name.as_str() {
                "Vector3Curve" => 0,
                "EulerRotationCurve" => 3,
                _ => continue,
            };
            for axis_curve in children(document, curve) {
                let axis = ["X", "Y", "Z"]
                    .iter()
                    .position(|axis| name(axis_curve).eq_ignore_ascii_case(axis));
                if let Some(axis) = axis
                    && axis_curve.class_name == "FloatCurve"
                    && channels[offset + axis].is_empty()
                {
                    channels[offset + axis] = float_curve(axis_curve);
                }
            }
        }
        return Some(Self::Part {
            name: instance_name.to_owned(),
            channels,
            children: child_tracks,
        });
    }

    /// Adds every tick this track or a track under it has a key at
    fn collect_ticks(&self, ticks: &mut BTreeSet<u32>) {
        match self {
            Self::Part {
                channels, children, ..
            } => {
                ticks.extend(channels.iter().flat_map(Channel::keys));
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
                channels,
                children,
            } => {
                let keyed = channels.iter().any(|channel| !channel.is_empty());
                let pose = if keyed {
                    let [x, y, z, rx, ry, rz] =
                        channels.each_ref().map(|channel| sample(channel, tick));
                    Transform::from_euler_xyz(DVec3::new(x, y, z), [rx, ry, rz])
                } else {
                    Transform::IDENTITY
                };
                let properties = [
                    ("Name", Variant::String(name.clone())),
                    ("Weight", weight(keyed)),
                    ("CFrame", pose.into()),
                ];
                (add(document, "Pose", Some(parent), properties)?, children)
            }
            Self::FaceControls { children } => {
                let properties = [("Name", Variant::String("FaceControls".to_owned()))];
                (add(document, "Folder", Some(parent), properties)?, children)
            }
            Self::FaceControl { name, keys } => {
                let properties = [
                    ("Name", Variant::String(name.clone())),
                    ("Weight", weight(!keys.is_empty())),
                    ("Value", Variant::Float64(sample(keys, tick))),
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

/// Replaces every CurveAnimation in the document with a KeyframeSequence
/// that has a keyframe at each tick any curve has a key at
pub(super) fn to_keyframes(document: &mut Document) -> Result<(), AnimationError> {
    for referent in of_class(document, "CurveAnimation") {
        let Some(curve_animation) = document.get(referent) else {
            continue;
        };
        let parent = curve_animation.parent();

        // Read the whole curve tree before the document changes
        let tracks: Vec<Track> = children(document, curve_animation)
            .filter_map(|child| Track::read(document, child, name(curve_animation)))
            .collect();
        let markers = markers(document, referent);
        let mut pose_ticks = BTreeSet::new();
        for track in &tracks {
            track.collect_ticks(&mut pose_ticks);
        }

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

/// Replaces every KeyframeSequence in the document with a CurveAnimation.
/// Each part of the first keyframe's pose tree gets a folder with position
/// and Euler rotation curves keyed at every keyframe that poses it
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

        // The parts are those of the first keyframe, and each gets a key
        // wherever a keyframe poses it with weight
        let bones: Vec<Bone> = children(document, keyframes[0])
            .filter_map(|child| Bone::read(document, child))
            .collect();
        let mut keys: BTreeMap<String, Vec<(f64, Transform)>> = BTreeMap::new();
        for keyframe in &keyframes {
            let time = number(keyframe, "Time").unwrap_or_default();
            collect_keys(document, keyframe, time, &mut keys);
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
        for bone in &bones {
            bone.add_folder(document, curve_animation, &keys, &times)?;
        }
        document.remove(referent);
    }
    return Ok(());
}

/// A part in a keyframe's pose tree, with the parts attached under it
struct Bone {
    /// The part's name
    name: String,
    /// The parts attached under this one
    children: Vec<Bone>,
}

impl Bone {
    /// The bone a Pose stands for, or `None` for anything but a named Pose
    fn read(document: &Document, instance: &Instance) -> Option<Self> {
        if instance.class_name != "Pose" || name(instance).is_empty() {
            return None;
        }
        return Some(Self {
            name: name(instance).to_owned(),
            children: children(document, instance)
                .filter_map(|child| Self::read(document, child))
                .collect(),
        });
    }

    /// Adds the bone's folder under `parent`, with its position and rotation
    /// curves and the folders of the bones under it. A bone no keyframe
    /// poses holds the identity at every time
    fn add_folder(
        &self,
        document: &mut Document,
        parent: Referent,
        keys: &BTreeMap<String, Vec<(f64, Transform)>>,
        times: &[f64],
    ) -> Result<(), AnimationError> {
        let rest: Vec<(f64, Transform)>;
        let bone_keys = match keys.get(&self.name) {
            Some(bone_keys) => bone_keys.as_slice(),
            None => {
                rest = times
                    .iter()
                    .map(|&time| (time, Transform::IDENTITY))
                    .collect();
                rest.as_slice()
            }
        };
        let bone_times: Vec<f64> = bone_keys.iter().map(|(time, _)| *time).collect();
        let positions: Vec<[f64; 3]> = bone_keys
            .iter()
            .map(|(_, pose)| pose.position.to_array())
            .collect();
        let rotations: Vec<[f64; 3]> = bone_keys.iter().map(|(_, pose)| pose.euler_xyz()).collect();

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
        add_axis_curves(document, position, &bone_times, &positions)?;
        let rotation = add(
            document,
            "EulerRotationCurve",
            Some(folder),
            [
                ("Name", Variant::String("Rotation".to_owned())),
                ("RotationOrder", Variant::Enum(EnumValue { value: 0 })),
            ],
        )?;
        add_axis_curves(document, rotation, &bone_times, &rotations)?;

        for child in &self.children {
            child.add_folder(document, folder, keys, times)?;
        }
        return Ok(());
    }
}

/// Adds the poses with weight under an instance to `keys`, by part name,
/// following the tree of Poses down from it
fn collect_keys(
    document: &Document,
    instance: &Instance,
    time: f64,
    keys: &mut BTreeMap<String, Vec<(f64, Transform)>>,
) {
    for pose in children(document, instance).filter(|child| child.class_name == "Pose") {
        let part = name(pose);
        if !part.is_empty() && number(pose, "Weight").unwrap_or(1.) > 0. {
            let frame = match pose.properties.get("CFrame") {
                Some(Variant::CFrame(frame)) => Transform::from(frame),
                _ => Transform::IDENTITY,
            };
            keys.entry(part.to_owned()).or_default().push((time, frame));
        }
        collect_keys(document, pose, time, keys);
    }
}

/// Adds FloatCurves named X, Y and Z under `parent`, keying each axis of
/// `values` at `times`
fn add_axis_curves(
    document: &mut Document,
    parent: Referent,
    times: &[f64],
    values: &[[f64; 3]],
) -> Result<(), AnimationError> {
    for (axis, axis_name) in ["X", "Y", "Z"].into_iter().enumerate() {
        let axis_values: Vec<f64> = values.iter().map(|value| value[axis]).collect();
        let properties = [
            ("Name", Variant::String(axis_name.to_owned())),
            (
                "ValuesAndTimes",
                Variant::BinaryString(encode_keys(times, &axis_values)),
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

/// A channel's value at `tick`: its key there, or else a straight line
/// between the keys either side, or else the nearest key, or else 0
fn sample(channel: &Channel, tick: u32) -> f64 {
    if let Some(&value) = channel.get(&tick) {
        return value;
    }
    let before = channel.range(..tick).next_back();
    let after = channel
        .range((Bound::Excluded(tick), Bound::Unbounded))
        .next();
    return match (before, after) {
        (Some((&start, &from)), Some((&end, &to))) => {
            let alpha = f64::from(tick - start) / f64::from(end - start);
            from + (to - from) * alpha
        }
        (Some((_, &value)), None) | (None, Some((_, &value))) => value,
        (None, None) => 0.,
    };
}

/// The keys of a FloatCurve's `ValuesAndTimes`, or none if it is missing
/// or malformed. The data is a `u32` version and key count, then a 14-byte
/// record per key holding its value at byte 2, then a `u32` type and count
/// and a `u32` tick per key
fn float_curve(instance: &Instance) -> Channel {
    let Some(data) = bytes(instance, "ValuesAndTimes") else {
        return Channel::new();
    };
    let Some(key_count) = word_at(data, 4).map(|count| count as usize) else {
        return Channel::new();
    };
    let times_offset = key_count.saturating_mul(14).saturating_add(8);
    let Some(time_count) = word_at(data, times_offset.saturating_add(4)) else {
        return Channel::new();
    };

    // Pair each key's value with its tick, as far as both tables go
    let mut keys = Channel::new();
    for index in 0..key_count.min(time_count as usize) {
        let value = word_at(data, 8 + index * 14 + 2).map(f32::from_bits);
        let tick = word_at(data, times_offset + 8 + index * 4);
        let (Some(value), Some(tick)) = (value, tick) else {
            return Channel::new();
        };
        keys.insert(tick, f64::from(value));
    }
    return keys;
}

/// The little-endian `u32` at a byte offset, if the data reaches it
fn word_at(data: &[u8], offset: usize) -> Option<u32> {
    let field = data.get(offset..offset.checked_add(4)?)?;
    return Some(u32::from_le_bytes(field.try_into().ok()?));
}

/// The `ValuesAndTimes` of a FloatCurve with linear keys of these values at
/// these times in seconds
fn encode_keys(times: &[f64], values: &[f64]) -> Vec<u8> {
    let count = values.len() as u32;
    let mut out = Vec::with_capacity(16 + values.len() * 18);
    out.extend(2u32.to_le_bytes());
    out.extend(count.to_le_bytes());
    for &value in values {
        out.extend([1, 0]);
        out.extend((value as f32).to_le_bytes());
        out.extend([0; 8]);
    }
    out.extend(1u32.to_le_bytes());
    out.extend(count.to_le_bytes());
    for &time in times {
        out.extend(ticks(time).to_le_bytes());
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
