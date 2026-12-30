//! Reading the keyframes of a KeyframeSequence for playback

use std::collections::BTreeMap;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::easing::{Easing, Motion};
use super::{name, number};
use crate::rbx::{Document, Instance, Variant};
use crate::transform::Transform;

/// The poses of an animation at one moment
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.animation", frozen))]
#[derive(Clone, Debug, PartialEq)]
pub struct Keyframe {
    /// Seconds from the start of the animation
    pub time: f64,
    /// The transform of each posed part relative to its joint's rest pose,
    /// by part name
    pub poses: BTreeMap<String, Transform>,
    /// The movement each part is in from this keyframe on, by part name, for
    /// the parts that don't move in a line to their pose in the next one
    pub(super) motions: BTreeMap<String, Motion>,
}

/// The keyframes of every KeyframeSequence in the document, sorted by time,
/// with each part posed in every keyframe. Poses with no weight are left
/// out, and [`fill_gaps`] fills them back in from the keyframes around
/// them. Keyframes that pose nothing, such as those holding only markers,
/// or whose time is not a finite number are skipped
pub(super) fn read(document: &Document) -> Vec<Keyframe> {
    let mut found: Vec<(Keyframe, BTreeMap<String, Easing>)> = document
        .instances()
        .filter(|instance| instance.class_name == "Keyframe")
        .map(|instance| {
            let mut keyframe = Keyframe {
                time: number(instance, "Time").unwrap_or_default(),
                poses: BTreeMap::new(),
                motions: BTreeMap::new(),
            };
            let mut easings = BTreeMap::new();
            for (pose, frame) in poses(document, instance) {
                let part = name(pose);
                keyframe.poses.insert(part.to_owned(), frame);
                easings.insert(part.to_owned(), Easing::read(pose));
            }
            return (keyframe, easings);
        })
        .filter(|(keyframe, _)| !keyframe.poses.is_empty() && keyframe.time.is_finite())
        .collect();

    found.sort_by(|(left, _), (right, _)| left.time.total_cmp(&right.time));
    let (mut keyframes, easings): (Vec<_>, Vec<_>) = found.into_iter().unzip();
    fill_gaps(&mut keyframes, &easings);
    return keyframes;
}

/// The named Poses with weight under a keyframe, and their transforms
fn poses<'a>(
    document: &'a Document,
    keyframe: &Instance,
) -> impl Iterator<Item = (&'a Instance, Transform)> {
    return document
        .descendants(keyframe.referent())
        .into_iter()
        .filter_map(|referent| document.get(referent))
        .filter(|pose| pose.class_name == "Pose" && !name(pose).is_empty())
        .filter(|pose| number(pose, "Weight").unwrap_or(1.) > 0.)
        .filter_map(|pose| match pose.properties.get("CFrame") {
            Some(Variant::CFrame(frame)) => Some((pose, Transform::from(frame))),
            _ => None,
        });
}

/// The names of the parts that [`read`] poses
pub(super) fn posed_parts(document: &Document) -> impl Iterator<Item = String> {
    return document
        .instances()
        .filter(|instance| instance.class_name == "Keyframe")
        .filter(|keyframe| number(keyframe, "Time").unwrap_or_default().is_finite())
        .flat_map(|keyframe| poses(document, keyframe))
        .map(|(pose, _)| name(pose).to_owned());
}

/// Poses every part in every keyframe. Roblox animations often key a few
/// parts far more densely than the rest, such as the face against the
/// body, and mark the parts a keyframe doesn't move with zero weight.
/// Between two keys a part moves with the easing of the first; before its
/// first and after its last it holds still
fn fill_gaps(keyframes: &mut [Keyframe], easings: &[BTreeMap<String, Easing>]) {
    if keyframes.len() < 2 {
        return;
    }

    // The keyframes each part is keyed in, with its pose and easing there
    let mut tracks: BTreeMap<String, Vec<(usize, Transform, Easing)>> = BTreeMap::new();
    for (index, (keyframe, easings)) in keyframes.iter().zip(easings).enumerate() {
        for ((part, &pose), &easing) in keyframe.poses.iter().zip(easings.values()) {
            tracks
                .entry(part.clone())
                .or_default()
                .push((index, pose, easing));
        }
    }

    for (part, keys) in tracks {
        let (first_index, first_pose, _) = keys[0];
        for keyframe in &mut keyframes[..first_index] {
            keyframe.poses.insert(part.clone(), first_pose);
        }

        for pair in keys.windows(2) {
            let [(start, from, easing), (end, to, _)] = [pair[0], pair[1]];
            let motion = Motion {
                times: [keyframes[start].time, keyframes[end].time],
                poses: [from, to],
                easing,
            };
            for keyframe in &mut keyframes[start + 1..end] {
                keyframe
                    .poses
                    .insert(part.clone(), motion.at(keyframe.time));
            }

            // Any piece of a movement in a line is itself one
            if !easing.is_linear() {
                for keyframe in &mut keyframes[start..end] {
                    keyframe.motions.insert(part.clone(), motion.clone());
                }
            }
        }

        let (last_index, last_pose, _) = keys[keys.len() - 1];
        for keyframe in &mut keyframes[last_index + 1..] {
            keyframe.poses.insert(part.clone(), last_pose);
        }
    }
}
