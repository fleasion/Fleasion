//! Reading the keyframes of a KeyframeSequence for playback

use std::collections::BTreeMap;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::{name, number};
use crate::rbx::{Document, Variant};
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
}

/// The keyframes of every KeyframeSequence in the document, sorted by time,
/// with each part posed in every keyframe. Poses with no weight are left
/// out, and [`fill_gaps`] fills them back in from the keyframes around
/// them. Keyframes that pose nothing, such as those holding only markers,
/// are skipped
pub(super) fn read(document: &Document) -> Vec<Keyframe> {
    let mut keyframes: Vec<Keyframe> = document
        .instances()
        .filter(|instance| instance.class_name == "Keyframe")
        .map(|keyframe| {
            let time = number(keyframe, "Time").unwrap_or_default();
            let poses = document
                .descendants(keyframe.referent())
                .into_iter()
                .filter_map(|referent| document.get(referent))
                .filter(|instance| instance.class_name == "Pose")
                .filter(|pose| number(pose, "Weight").unwrap_or(1.) > 0.)
                .filter_map(|pose| {
                    let Some(Variant::CFrame(frame)) = pose.properties.get("CFrame") else {
                        return None;
                    };
                    let part = name(pose);
                    return (!part.is_empty()).then(|| (part.to_owned(), Transform::from(frame)));
                })
                .collect();
            return Keyframe { time, poses };
        })
        .filter(|keyframe| !keyframe.poses.is_empty())
        .collect();

    keyframes.sort_by(|left, right| left.time.total_cmp(&right.time));
    fill_gaps(&mut keyframes);
    return keyframes;
}

/// Poses every part in every keyframe. Roblox animations often key a few
/// parts far more densely than the rest, such as the face against the
/// body, and mark the parts a keyframe doesn't move with zero weight.
/// Between two keys a part is interpolated; before its first and after its
/// last it holds still
fn fill_gaps(keyframes: &mut [Keyframe]) {
    if keyframes.len() < 2 {
        return;
    }

    // The keyframes each part is keyed in, and its pose there
    let mut tracks: BTreeMap<String, Vec<(usize, Transform)>> = BTreeMap::new();
    for (index, keyframe) in keyframes.iter().enumerate() {
        for (part, &pose) in &keyframe.poses {
            tracks.entry(part.clone()).or_default().push((index, pose));
        }
    }

    for (part, keys) in tracks {
        let (first_index, first_pose) = keys[0];
        for keyframe in &mut keyframes[..first_index] {
            keyframe.poses.insert(part.clone(), first_pose);
        }

        // Interpolate by time across each run of keyframes without the part
        for pair in keys.windows(2) {
            let [(start, start_pose), (end, end_pose)] = [pair[0], pair[1]];
            let start_time = keyframes[start].time;
            let span = keyframes[end].time - start_time;
            for keyframe in &mut keyframes[start + 1..end] {
                let alpha = if span > 0. {
                    (keyframe.time - start_time) / span
                } else {
                    0.
                };
                keyframe
                    .poses
                    .insert(part.clone(), start_pose.lerp(&end_pose, alpha));
            }
        }

        let (last_index, last_pose) = keys[keys.len() - 1];
        for keyframe in &mut keyframes[last_index + 1..] {
            keyframe.poses.insert(part.clone(), last_pose);
        }
    }
}
