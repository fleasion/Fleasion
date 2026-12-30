//! Posing a rig's parts at any moment of an animation, for a viewer to draw
//!
//! A rig comes from a model document: its parts are the instances with a
//! size and a CFrame, and its Motor6D joints hang each part from another.
//! Without a rig document, each posed part becomes a loose block. Each part
//! is drawn with its body part's mesh from the built-in rigs, or as a box of
//! its size without one, and keeps its color apart from that white mesh.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::{AnimationError, Keyframe, Rig, name, number, rig_of_keyframes, rigs};
use crate::mesh::Geometry;
use crate::rbx::{Color3, Document, Instance, Referent, Variant, Vector3};
use crate::source::Source;
use crate::transform::Transform;

/// Parts that root a rig, best first. Otherwise the first part does
const ROOT_PARTS: [&str; 5] = [
    "HumanoidRootPart",
    "LowerTorso",
    "Torso",
    "UpperTorso",
    "Head",
];

/// The size of each placeholder block, in studs
const BLOCK_SIZE: f32 = 0.5;

/// Medium stone grey, the color Roblox gives a part by default
const DEFAULT_PART_COLOR: Color3 = Color3 {
    r: 163. / 255.,
    g: 162. / 255.,
    b: 165. / 255.,
};

/// Placeholder blocks per row, and the distance between them in studs
const BLOCKS_PER_ROW: usize = 5;
const BLOCK_SPACING: f64 = 1.5;

/// A part of a rig, as playback places it
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.animation", frozen, eq)
)]
#[derive(Clone, Debug, PartialEq)]
pub struct RigPart {
    /// The part's name, which the animation's poses use
    pub name: String,
    /// The part's size in studs
    pub size: Vector3,
    /// How see-through Roblox draws the part, from 0 for opaque to 1 for
    /// invisible, as the HumanoidRootPart is
    pub transparency: f32,
    /// The part's color. Its mesh is white, for a viewer to draw in this
    /// color or any other
    pub color: Color3,
    /// The triangles to draw the part with, in its own space: its body
    /// part's mesh, or a box of its size
    pub geometry: Arc<Geometry>,
}

impl RigPart {
    /// A part drawn with `mesh`, or a box of its size without one
    pub(super) fn new(
        name: String,
        size: Vector3,
        transparency: f32,
        color: Color3,
        mesh: Option<Arc<Geometry>>,
    ) -> Self {
        let geometry = mesh.unwrap_or_else(|| {
            let size = [f64::from(size.x), f64::from(size.y), f64::from(size.z)];
            return Arc::new(Geometry::cuboid(size));
        });
        return Self {
            name,
            size,
            transparency,
            color,
            geometry,
        };
    }
}

/// A Motor6D, by the indices of the parts it joins
#[derive(Clone, Debug, PartialEq)]
pub(super) struct Joint {
    /// The part the joint hangs from
    pub(super) part0: usize,
    /// The part the joint moves
    pub(super) part1: usize,
    /// The joint's offset from `part0`
    pub(super) c0: Transform,
    /// The inverse of the joint's offset from `part1`
    pub(super) c1_inverse: Transform,
}

/// A rig's parts at rest and the joints between them, which playback poses
#[derive(Clone, Debug, PartialEq)]
pub(super) struct Skeleton {
    pub(super) parts: Vec<RigPart>,
    /// Each part's rest pose, in world space
    pub(super) rest: Vec<Transform>,
    pub(super) joints: Vec<Joint>,
    /// The part the joints hang from
    pub(super) root: usize,
}

impl Skeleton {
    /// The skeleton of a rig's model document. Its parts are the instances
    /// with a size and a CFrame, in document order, each drawn with
    /// `mesh(name)` or a box, and its Motor6Ds join them. Fails if the
    /// document has no parts
    pub(super) fn read(
        document: &Document,
        mesh: impl Fn(&str) -> Option<Arc<Geometry>>,
    ) -> Result<Self, AnimationError> {
        let mut parts = Vec::new();
        let mut rest = Vec::new();
        let mut indices = HashMap::new();
        for instance in document.instances() {
            let (Some(size), Some(Variant::CFrame(frame))) =
                (size(instance), instance.properties.get("CFrame"))
            else {
                continue;
            };
            indices.insert(instance.referent(), parts.len());
            let part_name = match name(instance) {
                "" => instance.class_name.to_string(),
                part_name => part_name.to_owned(),
            };
            let transparency = number(instance, "Transparency").unwrap_or(0.) as f32;
            let part_mesh = mesh(&part_name);
            let color = color(instance);
            parts.push(RigPart::new(
                part_name,
                size,
                transparency,
                color,
                part_mesh,
            ));
            rest.push(Transform::from(frame));
        }
        if parts.is_empty() {
            return Err(AnimationError::NoRigParts);
        }

        // Joints between two known parts
        let joints = document
            .instances()
            .filter(|instance| instance.class_name == "Motor6D")
            .filter_map(|motor| joint(motor, &indices))
            .collect();

        let root = ROOT_PARTS
            .iter()
            .find_map(|root| parts.iter().position(|part| part.name == *root))
            .unwrap_or(0);
        return Ok(Self {
            parts,
            rest,
            joints,
            root,
        });
    }
}

/// An animation's keyframes on a rig, posing every part at any moment
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.animation", frozen))]
#[derive(Clone, Debug)]
pub struct Playback {
    rig: Rig,
    parts: Vec<RigPart>,
    /// Each part's rest pose, in world space
    rest: Vec<Transform>,
    joints: Vec<Joint>,
    /// The part the joints hang from, or `None` for loose blocks
    root: Option<usize>,
    keyframes: Vec<Keyframe>,
}

impl Playback {
    /// Play an animation, from data or a file, on the built-in model of the
    /// rig its poses move, or on a loose block for each posed part when it
    /// moves neither player rig
    pub fn read<'a>(source: impl Into<Source<'a>>) -> Result<Self, AnimationError> {
        return Self::on_built_in_rig(super::keyframes(source)?);
    }

    /// Play keyframes on the built-in rig they move, or on a loose block for
    /// each posed part when they move neither player rig. Fails if there
    /// are no keyframes
    pub(crate) fn on_built_in_rig(keyframes: Vec<Keyframe>) -> Result<Self, AnimationError> {
        if keyframes.is_empty() {
            return Err(AnimationError::NoKeyframes);
        }
        let rig = rig_of_keyframes(&keyframes);
        return Ok(match rigs::skeleton(rig) {
            Some(skeleton) => Self::posed(rig, skeleton.clone(), keyframes),
            None => Self::blocks(keyframes),
        });
    }

    /// Play keyframes on `rig_document`, a model of the rig they move, or
    /// on a loose block for each posed part without one. Fails if there are
    /// no keyframes, or the document has no parts
    pub fn new(
        keyframes: Vec<Keyframe>,
        rig_document: Option<&Document>,
    ) -> Result<Self, AnimationError> {
        if keyframes.is_empty() {
            return Err(AnimationError::NoKeyframes);
        }
        let Some(document) = rig_document else {
            return Ok(Self::blocks(keyframes));
        };
        let rig = rig_of_keyframes(&keyframes);
        let skeleton = Skeleton::read(document, |name| rigs::part_mesh(rig, name))?;
        return Ok(Self::posed(rig, skeleton, keyframes));
    }

    /// Keyframes posing a rig's skeleton
    fn posed(rig: Rig, skeleton: Skeleton, keyframes: Vec<Keyframe>) -> Self {
        return Self {
            rig,
            parts: skeleton.parts,
            rest: skeleton.rest,
            joints: skeleton.joints,
            root: Some(skeleton.root),
            keyframes,
        };
    }

    /// A loose block for each posed part, by name, laid out in rows
    fn blocks(keyframes: Vec<Keyframe>) -> Self {
        let names: BTreeSet<&String> = keyframes
            .iter()
            .flat_map(|keyframe| keyframe.poses.keys())
            .collect();
        let size = Vector3 {
            x: BLOCK_SIZE,
            y: BLOCK_SIZE,
            z: BLOCK_SIZE,
        };

        // The root is hidden in a player rig, so its block is see-through too
        let parts = names
            .iter()
            .map(|part_name| {
                let root = part_name.eq_ignore_ascii_case("HumanoidRootPart");
                let transparency = if root { 1. } else { 0. };
                let name = (*part_name).clone();
                return RigPart::new(name, size, transparency, DEFAULT_PART_COLOR, None);
            })
            .collect();
        let rest = (0..names.len())
            .map(|index| {
                let column = (index % BLOCKS_PER_ROW) as f64;
                let row = (index / BLOCKS_PER_ROW) as f64;
                let position = [column * BLOCK_SPACING - 3., 0., row * BLOCK_SPACING];
                return Transform::from_position(position.into());
            })
            .collect();
        return Self {
            rig: Rig::Unknown,
            parts,
            rest,
            joints: Vec::new(),
            root: None,
            keyframes,
        };
    }

    /// The rig's parts, in the order [`Playback::transforms`] gives them
    pub fn parts(&self) -> &[RigPart] {
        &self.parts
    }

    /// The rig the parts belong to, or [`Rig::Unknown`] for loose blocks
    pub fn rig(&self) -> Rig {
        self.rig
    }

    /// The time of the last keyframe, in seconds
    pub fn duration(&self) -> f64 {
        self.keyframes[self.keyframes.len() - 1].time
    }

    /// Every part's world transform at `time` seconds, clamped to the
    /// animation, or at its start if `time` is not a number. A part no joint
    /// reaches from the root stays at rest
    pub fn transforms(&self, time: f64) -> Vec<Transform> {
        let poses = self.poses(time);
        let pose = |part: usize| poses.get(&self.parts[part].name).copied();

        // Loose blocks move on their own
        let Some(root) = self.root else {
            return (0..self.parts.len())
                .map(|part| self.rest[part] * pose(part).unwrap_or(Transform::IDENTITY))
                .collect();
        };

        // Each joint places its part from its parent's place, once the
        // parent has one: parent * C0 * pose * C1⁻¹
        let mut world: Vec<Option<Transform>> = vec![None; self.parts.len()];
        world[root] = Some(self.rest[root] * pose(root).unwrap_or(Transform::IDENTITY));
        loop {
            let mut changed = false;
            for joint in &self.joints {
                let Some(parent) = world[joint.part0] else {
                    continue;
                };
                if world[joint.part1].is_some() {
                    continue;
                }
                let moved = pose(joint.part1).unwrap_or(Transform::IDENTITY);
                world[joint.part1] = Some(parent * joint.c0 * moved * joint.c1_inverse);
                changed = true;
            }
            if !changed {
                break;
            }
        }
        return world
            .iter()
            .zip(&self.rest)
            .map(|(placed, rest)| placed.unwrap_or(*rest))
            .collect();
    }

    /// Each posed part's pose at `time`, between the keyframes around it
    fn poses(&self, time: f64) -> BTreeMap<String, Transform> {
        let (before, after, alpha) = self.around(time);
        let mut poses = after.poses.clone();
        for (part, start) in &before.poses {
            let pose = match (before.motions.get(part), after.poses.get(part)) {
                (Some(motion), _) => motion.at(time),
                (None, Some(end)) => start.lerp(end, alpha),
                (None, None) => *start,
            };
            poses.insert(part.clone(), pose);
        }
        return poses;
    }

    /// The keyframes before and after `time`, and how far between them it
    /// is, from 0 to 1. Before the first keyframe or after the last, both
    /// are that keyframe
    fn around(&self, time: f64) -> (&Keyframe, &Keyframe, f64) {
        let (first, last) = (
            &self.keyframes[0],
            &self.keyframes[self.keyframes.len() - 1],
        );
        if time.is_nan() || time <= first.time {
            return (first, first, 0.);
        }
        if time >= last.time {
            return (last, last, 0.);
        }
        let after = self
            .keyframes
            .partition_point(|keyframe| keyframe.time <= time)
            .min(self.keyframes.len() - 1);

        // Keyframes whose times are not numbers are neither before nor after
        if after == 0 {
            return (first, first, 0.);
        }
        let (before, after) = (&self.keyframes[after - 1], &self.keyframes[after]);
        let span = after.time - before.time;
        let alpha = if span > 0. {
            (time - before.time) / span
        } else {
            0.
        };
        return (before, after, alpha);
    }
}

/// A Motor6D's joint, or `None` unless it joins two parts and has both
/// offsets
fn joint(motor: &Instance, parts: &HashMap<Referent, usize>) -> Option<Joint> {
    let part = |property| match motor.properties.get(property) {
        Some(Variant::Ref(Some(referent))) => parts.get(referent).copied(),
        _ => None,
    };
    let offset = |property| match motor.properties.get(property) {
        Some(Variant::CFrame(frame)) => Some(Transform::from(frame)),
        _ => None,
    };
    let (part0, part1) = (part("Part0")?, part("Part1")?);
    let (c0, c1) = (offset("C0")?, offset("C1")?);
    return Some(Joint {
        part0,
        part1,
        c0,
        c1_inverse: c1.inverse(),
    });
}

/// A part's color, from its Color3uint8 as Roblox saves it or a Color, or
/// Roblox's default
fn color(instance: &Instance) -> Color3 {
    return match instance.properties.get("Color3uint8") {
        Some(Variant::Color3uint8(color)) => Color3 {
            r: f32::from(color.r) / 255.,
            g: f32::from(color.g) / 255.,
            b: f32::from(color.b) / 255.,
        },
        _ => match instance.properties.get("Color") {
            Some(Variant::Color3(color)) => *color,
            _ => DEFAULT_PART_COLOR,
        },
    };
}

/// A part's size, from whichever of Roblox's names for it the document uses
fn size(instance: &Instance) -> Option<Vector3> {
    return ["Size", "size", "InitialSize"].iter().find_map(|property| {
        match instance.properties.get(property) {
            Some(Variant::Vector3(size)) => Some(*size),
            _ => None,
        }
    });
}
