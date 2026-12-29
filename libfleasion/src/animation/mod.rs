//! Roblox animations: reading the poses of KeyframeSequence and
//! CurveAnimation documents, telling which avatar rig they move, converting
//! between the two kinds, retargeting keyframes between the R6 and R15
//! rigs, and posing a rig's parts for playback on the built-in R6 and R15
//! rigs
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

mod curve_keys;
mod curves;
mod easing;
mod keyframes;
mod playback;
#[cfg(feature = "python")]
pub(crate) mod python;
mod retarget;
#[cfg(test)]
mod rig_baking;
mod rigs;
#[cfg(test)]
mod tests;

use std::collections::BTreeSet;
use std::fmt;

use crate::rbx::{self, Document, Instance, RbxError, Referent, Variant};
use crate::source::Source;

pub use keyframes::Keyframe;
pub use playback::{Playback, RigPart};

/// How many levels of instances an animation may nest, far more than any rig
/// has. What walks an animation's tree calls itself for each level, and a
/// stack that overflows takes the whole program with it
const MAX_DEPTH: usize = 128;

/// The most poses the keyframes made of a document may hold, which is about
/// seventeen minutes of a whole R15 rig at 30 keyframes a second. A small file
/// can ask for far more, as every part is posed at every moment any part has a
/// key at
const MAX_POSES: usize = 500_000;

/// Body parts only the R6 rig has
const R6_SIGNATURE: [&str; 5] = ["Left Arm", "Right Arm", "Left Leg", "Right Leg", "Torso"];

/// Body parts only the R15 rig has, enough of them to tell it apart
const R15_SIGNATURE: [&str; 6] = [
    "LeftUpperArm",
    "RightUpperArm",
    "LowerTorso",
    "UpperTorso",
    "LeftUpperLeg",
    "RightUpperLeg",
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
    /// Instances are nested further than [`MAX_DEPTH`]
    TooDeep,
    /// Its keyframes would hold more than [`MAX_POSES`] poses
    TooLarge,
}

impl fmt::Display for AnimationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Rbx(error) => error.fmt(f),
            Self::NoAnimation => f.write_str("no KeyframeSequence or CurveAnimation found"),
            Self::NoKeyframes => f.write_str("no keyframes found"),
            Self::NoRigParts => f.write_str("no parts found in the rig"),
            Self::UnknownTarget => f.write_str("the target rig must be R6 or R15"),
            Self::TooDeep => f.write_str("the animation is nested too deeply"),
            Self::TooLarge => f.write_str("the animation has too many poses"),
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

/// The keyframes of every KeyframeSequence and CurveAnimation in a
/// document, for playback. Curves are sampled at their keys, and between
/// those where a line between two poses would not follow them. A part
/// missing from a keyframe takes its pose from the keyframes around it
pub fn keyframes<'a>(source: impl Into<Source<'a>>) -> Result<Vec<Keyframe>, AnimationError> {
    let mut document = decode(source)?;
    curves::to_keyframes(&mut document)?;
    return Ok(keyframes::read(&document));
}

/// The rig an animation's poses move. With `strict`, a pose of anything but
/// a player body part makes the rig unknown, so tool and prop animations
/// that also move an arm don't count as player animations
pub fn detect_rig<'a>(source: impl Into<Source<'a>>, strict: bool) -> Rig {
    return match decode(source) {
        Ok(document) => rig_of(&posed_parts(&document), strict),
        Err(_) => Rig::Unknown,
    };
}

/// The names of the parts a document's keyframes and curves pose, without
/// sampling the curves
fn posed_parts(document: &Document) -> BTreeSet<String> {
    let mut parts = curves::posed_parts(document);
    parts.extend(keyframes::posed_parts(document));
    return parts;
}

/// The rig these parts belong to. See [`detect_rig`] for `strict`
fn rig_of(parts: &BTreeSet<String>, strict: bool) -> Rig {
    let has_any = |known: &[&str]| known.iter().any(|part| parts.contains(*part));
    let only_player_parts = || {
        parts
            .iter()
            .all(|part| PLAYER_PARTS.contains(&part.as_str()))
    };
    if strict && !only_player_parts() {
        return Rig::Unknown;
    }
    if has_any(&R6_SIGNATURE) {
        return Rig::R6;
    }
    if has_any(&R15_SIGNATURE) {
        return Rig::R15;
    }
    return Rig::Unknown;
}

/// The rig keyframes' poses move, whatever else they pose
pub(crate) fn rig_of_keyframes(keyframes: &[Keyframe]) -> Rig {
    let parts = keyframes.iter().flat_map(|keyframe| keyframe.poses.keys());
    return rig_of(&parts.cloned().collect(), false);
}

/// The document as XML with every CurveAnimation converted to a
/// KeyframeSequence. Fails if it has no animation of either kind
pub fn to_keyframes<'a>(source: impl Into<Source<'a>>) -> Result<Vec<u8>, AnimationError> {
    let mut document = decode(source)?;
    require_animation(&document)?;
    curves::to_keyframes(&mut document)?;
    return Ok(rbx::xml::encode(&document));
}

/// Names what [`to_curves`] writes. It changes whenever the curves written
/// for the same animation would, so caches of converted files can be keyed
/// on it
pub const CURVES_VERSION: &[u8] = b"curves-v5-roblox-ticks-and-markers";

/// The document as XML with every KeyframeSequence converted to a
/// CurveAnimation. Fails if it has no animation of either kind
///
/// Every part any keyframe poses gets position and rotation curves, a
/// dynamic head's facial controls get curves in its `FaceControls` folder,
/// and keyframe markers become a MarkerCurve per event name.
///
/// With a `rig`, R6 or R15, an animation that moves the other player rig is
/// retargeted to it first, as [`convert_rig`] does. One that moves the same
/// rig, or no player rig, is converted as it is.
pub fn to_curves<'a>(
    source: impl Into<Source<'a>>,
    rig: Option<Rig>,
) -> Result<Vec<u8>, AnimationError> {
    let mut document = decode(source)?;
    require_animation(&document)?;

    // Only an animation that is retargeted is rebuilt from sampled keyframes,
    // so the rest keep their own curves
    if let Some(target) = rig.filter(|&rig| rig != Rig::Unknown) {
        let moved = rig_of(&posed_parts(&document), true);
        if moved != Rig::Unknown && moved != target {
            curves::to_keyframes(&mut document)?;
            retarget::retarget(&mut document, target)?;
        }
    }
    curves::to_curves(&mut document)?;
    return Ok(rbx::xml::encode(&document));
}

/// Names what [`convert_rig`] writes, for caches of converted files as
/// [`CURVES_VERSION`] is
pub const RIG_VERSION: &[u8] = b"rig-v4-roblox-ticks-and-in-out-easing";

/// The animation as XML keyframes retargeted to the `target` rig, R6 or
/// R15. CurveAnimations are converted to keyframes first. Fails if there are
/// no keyframes, or `target` is [`Rig::Unknown`]
pub fn convert_rig<'a>(
    source: impl Into<Source<'a>>,
    target: Rig,
) -> Result<Vec<u8>, AnimationError> {
    let mut document = decode(source)?;
    require_animation(&document)?;
    curves::to_keyframes(&mut document)?;
    retarget::retarget(&mut document, target)?;
    return Ok(rbx::xml::encode(&document));
}

/// The document of an animation. Fails if its instances are nested further
/// than [`MAX_DEPTH`]
fn decode<'a>(source: impl Into<Source<'a>>) -> Result<Document, AnimationError> {
    let document = rbx::decode(source)?;
    let mut level: Vec<&Instance> = document.roots().collect();
    for _ in 0..MAX_DEPTH {
        level = level
            .into_iter()
            .flat_map(|instance| children(&document, instance))
            .collect();
    }
    if !level.is_empty() {
        return Err(AnimationError::TooDeep);
    }
    return Ok(document);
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

/// The value of an enum property, or 0 without one
fn choice(instance: &Instance, property: &str) -> i64 {
    return match instance.properties.get(property) {
        Some(Variant::Enum(item)) => i64::from(item.value),
        _ => number(instance, property).unwrap_or_default() as i64,
    };
}

/// The bytes of a binary or string property
fn bytes<'a>(instance: &'a Instance, property: &str) -> Option<&'a [u8]> {
    return match instance.properties.get(property)? {
        Variant::BinaryString(data) => Some(data),
        Variant::SharedString(data) => Some(data),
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
