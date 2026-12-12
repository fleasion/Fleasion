//! Roblox animations: reading the poses of KeyframeSequence and
//! CurveAnimation documents, telling which avatar rig they move, converting
//! between the two kinds, retargeting keyframes between the R6 and R15
//! rigs, and posing a rig's parts for playback
//!
//! ```
//! use libfleasion::animation::{self, Rig};
//!
//! assert_eq!(animation::detect_rig(b"not an animation", true), Rig::Unknown);
//! ```
//!
//! Every function takes a [`Source`], data or a file, holding a binary or
//! XML document as Roblox delivers it, after a CDN metadata header or
//! compression, and returns XML. With the
//! `python` feature, this is also `libfleasion.animation`.

mod curves;
mod keyframes;
mod playback;
#[cfg(feature = "python")]
pub(crate) mod python;
mod retarget;
#[cfg(test)]
mod tests;

use std::fmt;
use std::ops::Mul;

use glam::{DMat3, DQuat, DVec3};

use crate::rbx::{self, Document, Instance, RbxError, Referent, Variant};
use crate::source::Source;

pub use keyframes::Keyframe;
pub use playback::{Playback, RigPart};

/// Body parts only the R6 rig has
const R6_SIGNATURE: [&str; 5] = ["Left Arm", "Right Arm", "Left Leg", "Right Leg", "Torso"];

/// Body parts only the R15 rig has, enough of them to tell it apart
const R15_SIGNATURE: [&str; 5] = [
    "LeftUpperArm",
    "RightUpperArm",
    "LowerTorso",
    "UpperTorso",
    "LeftUpperLeg",
];

/// Every body part of either player rig
const PLAYER_PARTS: [&str; 21] = [
    "HumanoidRootPart",
    "Head",
    "Torso",
    "Left Arm",
    "Right Arm",
    "Left Leg",
    "Right Leg",
    "UpperTorso",
    "LowerTorso",
    "LeftUpperArm",
    "LeftLowerArm",
    "LeftHand",
    "RightUpperArm",
    "RightLowerArm",
    "RightHand",
    "LeftUpperLeg",
    "LeftLowerLeg",
    "LeftFoot",
    "RightUpperLeg",
    "RightLowerLeg",
    "RightFoot",
];

/// Why an animation could not be read or converted. Raised in Python as
/// `libfleasion.animation.AnimationError`, a `ValueError`
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum AnimationError {
    /// The data is not a Roblox document, or is damaged
    Rbx(RbxError),
    /// The document has no KeyframeSequence or CurveAnimation
    NoAnimation,
    /// The document has no keyframe to retarget or play
    NoKeyframes,
    /// A rig document has no parts, instances with a size and a CFrame
    NoRigParts,
    /// A retarget asked for [`Rig::Unknown`] rather than R6 or R15
    UnknownTarget,
}

impl fmt::Display for AnimationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Rbx(error) => error.fmt(f),
            Self::NoAnimation => f.write_str("no KeyframeSequence or CurveAnimation found"),
            Self::NoKeyframes => f.write_str("no keyframes found"),
            Self::NoRigParts => f.write_str("no parts found in the rig"),
            Self::UnknownTarget => f.write_str("the target rig must be R6 or R15"),
        }
    }
}

impl std::error::Error for AnimationError {}

impl From<RbxError> for AnimationError {
    fn from(error: RbxError) -> Self {
        Self::Rbx(error)
    }
}

/// The avatar rig an animation moves
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Rig {
    /// The classic six-part rig
    R6,
    /// The fifteen-part rig
    R15,
    /// Not a player rig, or the poses could not be read
    Unknown,
}

impl Rig {
    /// Every rig, the unknown one last
    pub const ALL: [Self; 3] = [Self::R6, Self::R15, Self::Unknown];

    /// The rig's name: `R6`, `R15` or `unknown`
    pub const fn name(self) -> &'static str {
        return match self {
            Self::R6 => "R6",
            Self::R15 => "R15",
            Self::Unknown => "unknown",
        };
    }
}

/// A position and rotation, as Roblox's CFrame stores them
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct CFrame {
    /// The translation
    pub position: DVec3,
    /// The rotation matrix
    pub rotation: DMat3,
}

impl CFrame {
    /// No translation and no rotation
    pub const IDENTITY: Self = Self {
        position: DVec3::ZERO,
        rotation: DMat3::IDENTITY,
    };

    /// A CFrame from its twelve components as Roblox lists them: X, Y, Z,
    /// then the rotation matrix row by row
    pub const fn from_components(values: [f64; 12]) -> Self {
        let [x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22] = values;
        return Self {
            position: DVec3::new(x, y, z),
            rotation: DMat3::from_cols(
                DVec3::new(r00, r10, r20),
                DVec3::new(r01, r11, r21),
                DVec3::new(r02, r12, r22),
            ),
        };
    }

    /// The twelve components as Roblox lists them: X, Y, Z, then the
    /// rotation matrix row by row
    pub fn components(&self) -> [f64; 12] {
        let [x, y, z] = self.position.to_array();
        let rows = self.rotation.transpose().to_cols_array();
        let mut values = [x, y, z, 0., 0., 0., 0., 0., 0., 0., 0., 0.];
        values[3..].copy_from_slice(&rows);
        return values;
    }

    /// A CFrame rotated by Euler angles in radians, applied in Roblox's XYZ
    /// order: the matrix is `Rx * Ry * Rz`
    pub fn from_euler_xyz(position: DVec3, [x, y, z]: [f64; 3]) -> Self {
        let rotation =
            DMat3::from_rotation_x(x) * DMat3::from_rotation_y(y) * DMat3::from_rotation_z(z);
        return Self { position, rotation };
    }

    /// The XYZ Euler angles of the rotation, in radians. Where the Y angle
    /// is a right angle, X absorbs the whole rotation and Z is 0
    pub fn euler_xyz(&self) -> [f64; 3] {
        let [r00, r01, r02, _, r11, r12, _, r21, r22] = self.rotation.transpose().to_cols_array();
        let y = r02.clamp(-1., 1.).asin();
        if y.cos().abs() > 1e-6 {
            return [(-r12).atan2(r22), y, (-r01).atan2(r00)];
        }
        return [r21.atan2(r11), y, 0.];
    }

    /// The CFrame with its rotation transposed, which inverts a rigid
    /// transform
    pub fn inverse(&self) -> Self {
        let rotation = self.rotation.transpose();
        return Self {
            position: -(rotation * self.position),
            rotation,
        };
    }

    /// The CFrame `alpha` of the way to `other`: positions interpolate in a
    /// line and rotations along the shorter arc
    pub fn lerp(&self, other: &Self, alpha: f64) -> Self {
        let start = DQuat::from_mat3(&self.rotation);
        let end = DQuat::from_mat3(&other.rotation);
        return Self {
            position: self.position.lerp(other.position, alpha),
            rotation: DMat3::from_quat(start.slerp(end, alpha)),
        };
    }
}

impl Mul for CFrame {
    type Output = Self;

    /// The transform that applies `other`, then `self`
    fn mul(self, other: Self) -> Self {
        return Self {
            position: self.position + self.rotation * other.position,
            rotation: self.rotation * other.rotation,
        };
    }
}

impl From<&rbx::variant::CFrame> for CFrame {
    fn from(frame: &rbx::variant::CFrame) -> Self {
        let position = frame.position;
        let [row0, row1, row2] = frame.orientation.map(|row| row.map(f64::from));
        return Self::from_components([
            f64::from(position.x),
            f64::from(position.y),
            f64::from(position.z),
            row0[0],
            row0[1],
            row0[2],
            row1[0],
            row1[1],
            row1[2],
            row2[0],
            row2[1],
            row2[2],
        ]);
    }
}

impl From<CFrame> for rbx::CFrame {
    /// The frame as a document stores it, in single precision
    fn from(frame: CFrame) -> Self {
        return Self::from_components(frame.components().map(|value| value as f32));
    }
}

impl From<CFrame> for Variant {
    fn from(frame: CFrame) -> Self {
        return Variant::CFrame(frame.into());
    }
}

/// The keyframes of every KeyframeSequence and CurveAnimation in a
/// document, for playback. Curves are sampled at their keys, and a part
/// missing from a keyframe takes its pose from the keyframes around it
pub fn keyframes<'a>(source: impl Into<Source<'a>>) -> Result<Vec<Keyframe>, AnimationError> {
    let mut document = rbx::decode(source)?;
    curves::to_keyframes(&mut document)?;
    return Ok(keyframes::read(&document));
}

/// The rig an animation's poses move. With `strict`, a pose of anything but
/// a player body part makes the rig unknown, so tool and prop animations
/// that also move an arm don't count as player animations
pub fn detect_rig<'a>(source: impl Into<Source<'a>>, strict: bool) -> Rig {
    let Ok(keyframes) = keyframes(source) else {
        return Rig::Unknown;
    };
    return rig_of(&keyframes, strict);
}

/// The rig keyframes' poses move. See [`detect_rig`] for `strict`
pub(crate) fn rig_of(keyframes: &[Keyframe], strict: bool) -> Rig {
    let mut names = keyframes
        .iter()
        .flat_map(|keyframe| keyframe.poses.keys())
        .peekable();
    if names.peek().is_none() {
        return Rig::Unknown;
    }

    let names: Vec<&String> = names.collect();
    if strict
        && names
            .iter()
            .any(|name| !PLAYER_PARTS.contains(&name.as_str()))
    {
        return Rig::Unknown;
    }
    if names
        .iter()
        .any(|name| R6_SIGNATURE.contains(&name.as_str()))
    {
        return Rig::R6;
    }
    if names
        .iter()
        .any(|name| R15_SIGNATURE.contains(&name.as_str()))
    {
        return Rig::R15;
    }
    return Rig::Unknown;
}

/// The document as XML with every CurveAnimation converted to a
/// KeyframeSequence. Fails if it has no animation of either kind
pub fn to_keyframes<'a>(source: impl Into<Source<'a>>) -> Result<Vec<u8>, AnimationError> {
    let mut document = rbx::decode(source)?;
    require_animation(&document)?;
    curves::to_keyframes(&mut document)?;
    return Ok(rbx::xml::encode(&document));
}

/// The document as XML with every KeyframeSequence converted to a
/// CurveAnimation. Fails if it has no animation of either kind
pub fn to_curves<'a>(source: impl Into<Source<'a>>) -> Result<Vec<u8>, AnimationError> {
    let mut document = rbx::decode(source)?;
    require_animation(&document)?;
    curves::to_curves(&mut document)?;
    return Ok(rbx::xml::encode(&document));
}

/// The animation as XML keyframes retargeted to the `target` rig, R6 or
/// R15. CurveAnimations are converted to keyframes first. Fails if there are
/// no keyframes, or `target` is [`Rig::Unknown`]
pub fn convert_rig<'a>(
    source: impl Into<Source<'a>>,
    target: Rig,
) -> Result<Vec<u8>, AnimationError> {
    let mut document = rbx::decode(source)?;
    require_animation(&document)?;
    curves::to_keyframes(&mut document)?;
    retarget::retarget(&mut document, target)?;
    return Ok(rbx::xml::encode(&document));
}

/// Fails unless the document has a KeyframeSequence or CurveAnimation
fn require_animation(document: &Document) -> Result<(), AnimationError> {
    let has_animation = document.instances().any(|instance| {
        matches!(
            instance.class_name.as_str(),
            "KeyframeSequence" | "CurveAnimation"
        )
    });
    if !has_animation {
        return Err(AnimationError::NoAnimation);
    }
    return Ok(());
}

/// The instance's `Name`, or an empty string
fn name(instance: &Instance) -> &str {
    return match instance.properties.get("Name") {
        Some(Variant::String(text)) => text,
        _ => "",
    };
}

/// A numeric property as a double, whatever number type stores it
fn number(instance: &Instance, property: &str) -> Option<f64> {
    return match instance.properties.get(property)? {
        Variant::Float32(value) => Some(f64::from(*value)),
        Variant::Float64(value) => Some(*value),
        Variant::Int32(value) => Some(f64::from(*value)),
        Variant::Int64(value) => Some(*value as f64),
        _ => None,
    };
}

/// The bytes of a binary or string property
fn bytes<'a>(instance: &'a Instance, property: &str) -> Option<&'a [u8]> {
    return match instance.properties.get(property)? {
        Variant::BinaryString(data) | Variant::SharedString(data) => Some(data),
        Variant::String(text) => Some(text.as_bytes()),
        _ => None,
    };
}

/// The instance's children, in order
fn children<'a>(document: &'a Document, instance: &Instance) -> impl Iterator<Item = &'a Instance> {
    return instance
        .children()
        .iter()
        .filter_map(|&child| document.get(child));
}

/// The referents of every instance of a class, in document order
fn of_class(document: &Document, class_name: &str) -> Vec<Referent> {
    return document
        .instances()
        .filter(|instance| instance.class_name == class_name)
        .map(Instance::referent)
        .collect();
}

/// Adds an instance with these properties under `parent`, or as a root
fn add(
    document: &mut Document,
    class_name: &str,
    parent: Option<Referent>,
    properties: impl IntoIterator<Item = (&'static str, Variant)>,
) -> Result<Referent, AnimationError> {
    let referent = document.insert(class_name, parent)?;
    if let Some(instance) = document.get_mut(referent) {
        for (property, value) in properties {
            instance.properties.insert(property.to_owned(), value);
        }
    }
    return Ok(referent);
}
