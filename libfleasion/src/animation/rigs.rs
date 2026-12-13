//! The R6 and R15 rigs playback poses animations on: a model of each rig,
//! and a mesh for each of its body parts, built into the crate

use std::collections::HashMap;
use std::sync::{Arc, OnceLock};

use super::Rig;
use crate::mesh::Geometry;
use crate::rbx::{self, Document};

/// A built-in rig: its model document, and each body part's OBJ by name
struct BuiltIn {
    model: &'static [u8],
    parts: &'static [(&'static str, &'static [u8])],
}

/// A body part's name and its OBJ, from `rigs/<rig>/<name>.obj`
macro_rules! part {
    ($rig:literal, $name:literal) => {
        (
            $name,
            include_bytes!(concat!("rigs/", $rig, "/", $name, ".obj")),
        )
    };
}

const R6: BuiltIn = BuiltIn {
    model: include_bytes!("rigs/R6/model.rbxmx"),
    parts: &[
        part!("R6", "Head"),
        part!("R6", "Torso"),
        part!("R6", "Left Arm"),
        part!("R6", "Right Arm"),
        part!("R6", "Left Leg"),
        part!("R6", "Right Leg"),
    ],
};

const R15: BuiltIn = BuiltIn {
    model: include_bytes!("rigs/R15/model.rbxmx"),
    parts: &[
        part!("R15", "Head"),
        part!("R15", "UpperTorso"),
        part!("R15", "LowerTorso"),
        part!("R15", "LeftUpperArm"),
        part!("R15", "LeftLowerArm"),
        part!("R15", "LeftHand"),
        part!("R15", "RightUpperArm"),
        part!("R15", "RightLowerArm"),
        part!("R15", "RightHand"),
        part!("R15", "LeftUpperLeg"),
        part!("R15", "LeftLowerLeg"),
        part!("R15", "LeftFoot"),
        part!("R15", "RightUpperLeg"),
        part!("R15", "RightLowerLeg"),
        part!("R15", "RightFoot"),
    ],
};

/// A rig's decoded model and part meshes, read on first use
struct Loaded {
    model: Option<Document>,
    meshes: HashMap<&'static str, Arc<Geometry>>,
}

impl Loaded {
    fn read(built_in: &BuiltIn) -> Self {
        let meshes = built_in
            .parts
            .iter()
            .filter_map(|&(name, obj)| Some((name, Arc::new(Geometry::from_obj(obj).ok()?))))
            .collect();
        return Self {
            model: rbx::decode(built_in.model).ok(),
            meshes,
        };
    }
}

/// The built-in rig of a kind, read on first use, or `None` for
/// [`Rig::Unknown`]
fn loaded(rig: Rig) -> Option<&'static Loaded> {
    static R6_LOADED: OnceLock<Loaded> = OnceLock::new();
    static R15_LOADED: OnceLock<Loaded> = OnceLock::new();
    return match rig {
        Rig::R6 => Some(R6_LOADED.get_or_init(|| Loaded::read(&R6))),
        Rig::R15 => Some(R15_LOADED.get_or_init(|| Loaded::read(&R15))),
        Rig::Unknown => None,
    };
}

/// The built-in model of a rig, or `None` for [`Rig::Unknown`]
pub(super) fn model(rig: Rig) -> Option<&'static Document> {
    return loaded(rig)?.model.as_ref();
}

/// The built-in mesh of one of a rig's body parts, by the part's name, or
/// `None` for a part the rig has no mesh for
pub(super) fn part_mesh(rig: Rig, name: &str) -> Option<Arc<Geometry>> {
    return loaded(rig)?.meshes.get(name).cloned();
}
