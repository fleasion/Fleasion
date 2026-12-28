//! Retargeting keyframes between the R6 and R15 rigs. Each keyframe is
//! posed on a reference rig of the source kind, and the target rig's joints
//! are solved to put its parts where the source parts ended up. R15 to R6
//! follows Drone's animation converter plugin, R6 to R15 andy_wirus's 6to15
//! plugin, and the reference rigs come from the former

use std::collections::{BTreeMap, BTreeSet};

use glam::DVec3;

use super::curves::{BAKED_RATE, CHECKED_MOMENTS, MAX_EASED_STEPS, MIN_BAKED_STEPS, is_astray};
use super::easing::{Easing, Motion};
use super::{AnimationError, MAX_POSES, Rig, add, children, name, number, of_class};
use crate::rbx::{Document, EnumValue, Instance, Referent, Variant};
use crate::transform::Transform;

/// A Motor6D of a reference rig
struct Joint {
    /// The part the joint hangs from
    part0: &'static str,
    /// The part the joint moves
    part1: &'static str,
    /// The joint's offset from `part0`
    c0: Transform,
    /// The joint's offset from `part1`
    c1: Transform,
}

/// A CFrame from its twelve components, for the reference rig tables
const fn cframe(values: [f64; 12]) -> Transform {
    return Transform::from_components(values);
}

/// The parts of the R6 reference rig in its T-pose, in world space
const R6_PARTS: [(&str, Transform); 7] = [
    (
        "HumanoidRootPart",
        cframe([
            -30.5359077,
            17.4934483,
            -4.91273117,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    ),
    (
        "Torso",
        cframe([
            -30.5359077,
            17.4934483,
            -4.91273117,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    ),
    (
        "Left Leg",
        cframe([
            -31.0359077,
            15.4934483,
            -4.91273117,
            1.0,
            0.0,
            0.0,
            0.0,
            0.999999881,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    ),
    (
        "Right Leg",
        cframe([
            -30.0359077,
            15.4934483,
            -4.91273117,
            1.0,
            0.0,
            0.0,
            0.0,
            0.999999881,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    ),
    (
        "Left Arm",
        cframe([
            -32.0359077,
            17.4934483,
            -4.91273117,
            1.0,
            0.0,
            0.0,
            0.0,
            0.999999881,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    ),
    (
        "Right Arm",
        cframe([
            -29.0359077,
            17.4934483,
            -4.91273117,
            1.0,
            0.0,
            0.0,
            0.0,
            0.999999881,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    ),
    (
        "Head",
        cframe([
            -30.5359077,
            18.9934483,
            -4.91273117,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    ),
];

/// The Motor6D joints of the R6 reference rig, one per moving part
const R6_JOINTS: [Joint; 6] = [
    Joint {
        part0: "HumanoidRootPart",
        part1: "Torso",
        c0: cframe([0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, -0.0]),
        c1: cframe([0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, -0.0]),
    },
    Joint {
        part0: "Torso",
        part1: "Left Leg",
        c0: cframe([
            -1.0,
            -1.0,
            0.0,
            -4.37113883e-08,
            0.0,
            -1.0,
            0.0,
            0.99999994,
            0.0,
            1.0,
            0.0,
            -4.37113883e-08,
        ]),
        c1: cframe([
            -0.5,
            1.0,
            0.0,
            -4.37113883e-08,
            0.0,
            -1.0,
            0.0,
            0.99999994,
            0.0,
            1.0,
            0.0,
            -4.37113883e-08,
        ]),
    },
    Joint {
        part0: "Torso",
        part1: "Right Leg",
        c0: cframe([
            1.0,
            -1.0,
            0.0,
            -4.37113883e-08,
            0.0,
            1.0,
            -0.0,
            0.99999994,
            0.0,
            -1.0,
            0.0,
            -4.37113883e-08,
        ]),
        c1: cframe([
            0.5,
            1.0,
            0.0,
            -4.37113883e-08,
            0.0,
            1.0,
            0.0,
            0.99999994,
            0.0,
            -1.0,
            0.0,
            -4.37113883e-08,
        ]),
    },
    Joint {
        part0: "Torso",
        part1: "Left Arm",
        c0: cframe([
            -1.0,
            0.5,
            0.0,
            -4.37113883e-08,
            0.0,
            -1.0,
            0.0,
            0.99999994,
            0.0,
            1.0,
            0.0,
            -4.37113883e-08,
        ]),
        c1: cframe([
            0.5,
            0.5,
            0.0,
            -4.37113883e-08,
            0.0,
            -1.0,
            0.0,
            0.99999994,
            0.0,
            1.0,
            0.0,
            -4.37113883e-08,
        ]),
    },
    Joint {
        part0: "Torso",
        part1: "Right Arm",
        c0: cframe([
            1.0,
            0.5,
            0.0,
            -4.37113883e-08,
            0.0,
            1.0,
            -0.0,
            0.99999994,
            0.0,
            -1.0,
            0.0,
            -4.37113883e-08,
        ]),
        c1: cframe([
            -0.5,
            0.5,
            0.0,
            -4.37113883e-08,
            0.0,
            1.0,
            0.0,
            0.99999994,
            0.0,
            -1.0,
            0.0,
            -4.37113883e-08,
        ]),
    },
    Joint {
        part0: "Torso",
        part1: "Head",
        c0: cframe([0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, -0.0]),
        c1: cframe([
            0.0, -0.5, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, -0.0,
        ]),
    },
];

/// The parts of the R15 reference rig in its T-pose, in world space
const R15_PARTS: [(&str, Transform); 16] = [
    (
        "HumanoidRootPart",
        cframe([
            -32.125, 3.00001788, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "LowerTorso",
        cframe([
            -32.125, 2.19999027, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "UpperTorso",
        cframe([
            -32.125, 3.20000076, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "Head",
        cframe([
            -32.125, 4.50001812, 9.12472725, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "LeftUpperArm",
        cframe([
            -30.625, 3.36869121, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "LeftLowerArm",
        cframe([
            -30.625, 2.77594662, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "LeftHand",
        cframe([
            -30.625, 2.14997244, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "RightUpperArm",
        cframe([
            -33.625, 3.36869121, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "RightLowerArm",
        cframe([
            -33.625, 2.77594662, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "RightHand",
        cframe([
            -33.625, 2.14997244, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "LeftUpperLeg",
        cframe([
            -31.625, 1.57923579, 9.125, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "LeftLowerLeg",
        cframe([
            -31.625,
            0.799114883,
            9.125,
            -1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            -1.0,
        ]),
    ),
    (
        "LeftFoot",
        cframe([
            -31.625,
            0.150017977,
            9.12500095,
            -1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            -1.0,
        ]),
    ),
    (
        "RightUpperLeg",
        cframe([
            -32.625, 1.57923579, 9.12495232, -1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0,
        ]),
    ),
    (
        "RightLowerLeg",
        cframe([
            -32.625,
            0.799115002,
            9.125,
            -1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            -1.0,
        ]),
    ),
    (
        "RightFoot",
        cframe([
            -32.625,
            0.150018275,
            9.125,
            -1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            -1.0,
        ]),
    ),
];

/// The Motor6D joints of the R15 reference rig, one per moving part
const R15_JOINTS: [Joint; 15] = [
    Joint {
        part0: "HumanoidRootPart",
        part1: "LowerTorso",
        c0: cframe([0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]),
        c1: cframe([
            -1.1920929e-07,
            -0.199972257,
            -0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "LowerTorso",
        part1: "UpperTorso",
        c0: cframe([
            -1.1920929e-07,
            0.200024918,
            7.64462551e-20,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            -5.96046448e-08,
            -0.799985707,
            1.1920929e-07,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "UpperTorso",
        part1: "Head",
        c0: cframe([
            -5.96046448e-08,
            0.800017118,
            1.1920929e-07,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            -0.0,
            -0.500000119,
            -0.000272244215,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "UpperTorso",
        part1: "LeftUpperArm",
        c0: cframe([
            -1.0,
            0.56301713,
            1.1920929e-07,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            0.500000358,
            0.394326687,
            8.94069672e-08,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "LeftUpperArm",
        part1: "LeftLowerArm",
        c0: cframe([
            0.000479221344,
            -0.334056377,
            8.94069672e-08,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            0.000478625298,
            0.258688211,
            7.64462551e-20,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "LeftLowerArm",
        part1: "LeftHand",
        c0: cframe([
            0.000478625298,
            -0.5009287,
            7.64462551e-20,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            0.000478982925,
            0.125045404,
            5.96046448e-08,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "UpperTorso",
        part1: "RightUpperArm",
        c0: cframe([
            0.99999994,
            0.56301713,
            1.1920929e-07,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            -0.500000715,
            0.394326687,
            8.94069672e-08,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "RightUpperArm",
        part1: "RightLowerArm",
        c0: cframe([
            -5.96046448e-07,
            -0.334165096,
            8.94069672e-08,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            1.1920929e-07,
            0.258579493,
            7.64462551e-20,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "RightLowerArm",
        part1: "RightHand",
        c0: cframe([
            1.1920929e-07,
            -0.5009287,
            -6.86244753e-18,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            3.57627869e-07,
            0.125045404,
            5.96046448e-08,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "LowerTorso",
        part1: "LeftUpperLeg",
        c0: cframe([
            -0.500000119,
            -0.199972257,
            -0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            5.96046448e-08,
            0.420782208,
            -1.63912773e-07,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "LeftUpperLeg",
        part1: "LeftLowerLeg",
        c0: cframe([
            8.94069672e-08,
            -0.401102424,
            -4.29081496e-07,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            2.98023224e-08,
            0.379018486,
            -1.60860594e-07,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "LeftLowerLeg",
        part1: "LeftFoot",
        c0: cframe([
            -1.1920929e-07,
            -0.547157228,
            -2.21401592e-06,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            -1.78813934e-07,
            0.101939693,
            -1.7222776e-06,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "LowerTorso",
        part1: "RightUpperLeg",
        c0: cframe([
            0.499999881,
            -0.199972257,
            -1.91208565e-05,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            -0.0,
            0.420782268,
            -6.67300628e-05,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "RightUpperLeg",
        part1: "RightLowerLeg",
        c0: cframe([
            -0.0,
            -0.400946498,
            -2.18767891e-05,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            -0.0,
            0.379174292,
            2.5553607e-05,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
    Joint {
        part0: "RightLowerLeg",
        part1: "RightFoot",
        c0: cframe([
            -0.0,
            -0.547157168,
            7.62689815e-05,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
        c1: cframe([
            -0.0,
            0.101939559,
            7.64477954e-05,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]),
    },
];

/// The R15 parts posed from their parents, parents first
const R15_ORDER: [&str; 15] = [
    "LowerTorso",
    "UpperTorso",
    "Head",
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

/// The R15 part each R6 limb follows, and the offset that lines the R6 limb up
/// with it
const R6_FROM_R15: [(&str, &str, [f64; 3]); 5] = [
    ("Right Arm", "RightLowerArm", [0., 0.224, 0.]),
    ("Left Arm", "LeftLowerArm", [0., 0.224, 0.]),
    ("Right Leg", "RightLowerLeg", [0., 0.201, 0.]),
    ("Left Leg", "LeftLowerLeg", [0., 0.201, 0.]),
    ("Head", "Head", [0.; 3]),
];

/// How far the R6 torso sits below the R15 upper torso it follows
const TORSO_OFFSET: [f64; 3] = [0., -0.2, 0.];

/// The parts of a source rig that decide where a part of the target rig goes
struct Sources {
    /// The target rig's part
    part: &'static str,
    /// The source parts it stands for, the one its easing comes from first.
    /// It is posed only if one of them is
    own: &'static [&'static str],
    /// The source parts it hangs from in the target rig but not in the source
    /// rig, so that it has to make up for how they move
    carriers: &'static [&'static str],
}

impl Sources {
    const fn new(
        part: &'static str,
        own: &'static [&'static str],
        carriers: &'static [&'static str],
    ) -> Self {
        return Self {
            part,
            own,
            carriers,
        };
    }
}

/// The parts the R15 torso is made of
const R15_TORSO: &[&str] = &["UpperTorso", "LowerTorso"];

/// The R15 parts each R6 part follows
const R6_SOURCES: &[Sources] = &[
    Sources::new("HumanoidRootPart", &["HumanoidRootPart"], &[]),
    Sources::new("Torso", R15_TORSO, &[]),
    Sources::new("Head", &["Head"], R15_TORSO),
    Sources::new("Left Arm", &["LeftLowerArm", "LeftUpperArm"], R15_TORSO),
    Sources::new("Right Arm", &["RightLowerArm", "RightUpperArm"], R15_TORSO),
    Sources::new("Left Leg", &["LeftLowerLeg", "LeftUpperLeg"], R15_TORSO),
    Sources::new("Right Leg", &["RightLowerLeg", "RightUpperLeg"], R15_TORSO),
];

/// The R6 part each R15 part follows. Those further down a limb or the torso
/// keep their rest pose while the first turns the whole of it
const R15_SOURCES: &[Sources] = &[
    Sources::new("HumanoidRootPart", &["HumanoidRootPart"], &[]),
    Sources::new("LowerTorso", &["Torso"], &[]),
    Sources::new("UpperTorso", &["Torso"], &[]),
    Sources::new("Head", &["Head"], &[]),
    Sources::new("LeftUpperArm", &["Left Arm"], &[]),
    Sources::new("LeftLowerArm", &["Left Arm"], &[]),
    Sources::new("LeftHand", &["Left Arm"], &[]),
    Sources::new("RightUpperArm", &["Right Arm"], &[]),
    Sources::new("RightLowerArm", &["Right Arm"], &[]),
    Sources::new("RightHand", &["Right Arm"], &[]),
    Sources::new("LeftUpperLeg", &["Left Leg"], &[]),
    Sources::new("LeftLowerLeg", &["Left Leg"], &[]),
    Sources::new("LeftFoot", &["Left Leg"], &[]),
    Sources::new("RightUpperLeg", &["Right Leg"], &[]),
    Sources::new("RightLowerLeg", &["Right Leg"], &[]),
    Sources::new("RightFoot", &["Right Leg"], &[]),
];

/// The R15 part each R6 part maps onto
const R15_FROM_R6: [(&str, &str); 6] = [
    ("Torso", "LowerTorso"),
    ("Head", "Head"),
    ("Left Arm", "LeftUpperArm"),
    ("Right Arm", "RightUpperArm"),
    ("Left Leg", "LeftUpperLeg"),
    ("Right Leg", "RightUpperLeg"),
];

/// How long before and after a jump the poses around it are keyed, in seconds
const JUMP_MARGIN: f64 = 0.001;

/// The `EasingDirection`, `EasingStyle` and `Weight` of a pose
type Properties = [Variant; 3];

/// The properties of a pose that moves on in a line
fn in_a_line(weight: Variant) -> Properties {
    let linear = Variant::Enum(EnumValue { value: 0 });
    return [linear.clone(), linear, weight];
}

/// A pose a keyframe gives a part
struct Key {
    /// Which keyframe it is in, in order of time
    index: usize,
    /// The keyframe's time, in seconds
    time: f64,
    /// The transform relative to the joint's rest pose
    frame: Transform,
    /// How the part moves on to its next pose
    easing: Easing,
    properties: Properties,
}

impl Key {
    /// The key a Pose instance stands for, with defaults for missing values
    fn read(pose: &Instance, (index, time): (usize, f64)) -> Self {
        let frame = match pose.properties.get("CFrame") {
            Some(Variant::CFrame(frame)) => Transform::from(frame),
            _ => Transform::IDENTITY,
        };
        let mut properties = in_a_line(Variant::Float32(1.));
        for (value, property) in
            properties
                .iter_mut()
                .zip(["EasingDirection", "EasingStyle", "Weight"])
        {
            if let Some(own) = pose.properties.get(property) {
                *value = own.clone();
            }
        }
        return Self {
            index,
            time,
            frame,
            easing: Easing::read(pose),
            properties,
        };
    }

    /// Whether two keys hold the same pose, give or take the rounding of a
    /// document
    fn is_same(&self, other: &Self) -> bool {
        return self
            .frame
            .components()
            .iter()
            .zip(other.frame.components())
            .all(|(left, right)| (left - right).abs() < 1e-4);
    }

    /// The movement from this key to the part's next
    fn motion(&self, next: &Self) -> Motion {
        return Motion {
            times: [self.time, next.time],
            poses: [self.frame, next.frame],
            easing: self.easing,
        };
    }

    /// Whether the part gets anywhere between two times on its way to `next`
    fn moves(&self, next: &Self, [start, end]: [f64; 2]) -> bool {
        if self.is_same(next) {
            return false;
        }
        let motion = self.motion(next);
        let begin = motion.at(start);
        return CHECKED_MOMENTS
            .into_iter()
            .chain([1.])
            .any(|alpha| is_astray(&begin, &motion.at(start + (end - start) * alpha)));
    }

    /// Whether the piece of the movement to `next` between two keyframes has
    /// this key's easing too
    fn eases(&self, next: &Self, start: usize, end: usize) -> bool {
        let whole = self.index == start && next.index == end;
        let jumps_at_a_key = self.easing.step().is_some_and(|step| step.fract() == 0.);
        return whole || jumps_at_a_key || self.easing.is_linear();
    }
}

/// The poses a sequence's keyframes give each part, by part name and in
/// order of time. Poses without weight are left out, as the part is then
/// moving between the poses around them, and a part with no others has none
type Tracks = BTreeMap<String, Vec<Key>>;

/// The keys around keyframe `index`: the last one up to it, and the first
/// after it
fn around(keys: &[Key], index: usize) -> (Option<&Key>, Option<&Key>) {
    let after = keys.partition_point(|key| key.index <= index);
    return (keys[..after].last(), keys.get(after));
}

/// The pose a part has at `time`, when keyframe `index` is the last one up to
/// then: that of a key there, or one on the way between those around it.
/// `None` for a part without keys
fn sampled(keys: &[Key], index: usize, time: f64) -> Option<Transform> {
    return match around(keys, index) {
        (Some(from), Some(to)) if time > from.time => Some(from.motion(to).at(time)),
        (Some(key), _) | (None, Some(key)) => Some(key.frame),
        (None, None) => None,
    };
}

/// Whether a part holds still around keyframe `index`, whatever key it has
/// there
fn is_still(keys: &[Key], index: usize) -> bool {
    let Ok(place) = keys.binary_search_by_key(&index, |key| key.index) else {
        return true;
    };
    let pairs = keys[place.saturating_sub(1)..].windows(2).take(2);
    return pairs
        .filter(|pair| pair[0].index == index || pair[1].index == index)
        .all(|pair| pair[0].is_same(&pair[1]));
}

/// The keyframes a part following these sources is posed in: those that pose
/// any of them, but for one that would only cut the curved movement of one
/// source where the others hold still
fn posed_keyframes(sources: &[&[Key]]) -> Vec<usize> {
    let keyed: BTreeSet<usize> = sources
        .iter()
        .copied()
        .flatten()
        .map(|key| key.index)
        .collect();
    let is_curved = |keys: &&[Key], index: usize| match around(keys, index) {
        (Some(from), Some(to)) => {
            from.index < index && !from.easing.is_linear() && !from.is_same(to)
        }
        _ => false,
    };
    return keyed
        .into_iter()
        .filter(|&index| {
            let is_cut = sources.iter().any(|keys| is_curved(keys, index));
            return !is_cut || !sources.iter().all(|keys| is_still(keys, index));
        })
        .collect();
}

/// The properties of the poses a keyframe gives the target rig, by part name
type Posed = BTreeMap<&'static str, Properties>;

/// What each keyframe of a sequence poses, and what those added between them
/// do, by the bits of their times
type TargetPoses = (Vec<Posed>, BTreeMap<u32, Posed>);

/// The keyframes of a sequence, and what they are retargeted to
struct Retarget {
    target: Rig,
    /// When each keyframe is, in order
    times: Vec<f64>,
    tracks: Tracks,
}

impl Retarget {
    /// The poses of the target rig's parts at `time`, when keyframe `index` is
    /// the last one up to then. Those not among them rest
    fn poses(&self, index: usize, time: f64) -> BTreeMap<&'static str, Transform> {
        let poses: BTreeMap<&str, Transform> = self
            .tracks
            .iter()
            .filter_map(|(part, keys)| Some((part.as_str(), sampled(keys, index, time)?)))
            .collect();
        return match self.target {
            Rig::R6 => r15_to_r6(&poses),
            _ => r6_to_r15(&poses),
        };
    }

    /// The last keyframe up to `time`
    fn keyframe_at(&self, time: f64) -> usize {
        return self
            .times
            .partition_point(|keyframe| keyframe.total_cmp(&time).is_le())
            .saturating_sub(1);
    }

    /// How a part moves on from keyframe `start`, when it is posed next in
    /// `end`: its pose's properties, and the times between the two at which it
    /// needs more poses to follow its sources
    fn movement(
        &self,
        part: &str,
        sources: &[&[Key]],
        start: usize,
        end: Option<usize>,
    ) -> (Properties, Vec<f32>) {
        let Some(end) = end else {
            let last = sources
                .iter()
                .find_map(|keys| around(keys, start).0.filter(|key| key.index == start));
            let properties = last.map_or(in_a_line(Variant::Float32(1.)), |key| {
                key.properties.clone()
            });
            return (properties, Vec::new());
        };

        // The movements the sources are in, and those that go anywhere before
        // the next keyframe
        let times = [self.times[start], self.times[end]];
        let movements: Vec<(&Key, &Key)> = sources
            .iter()
            .filter_map(|keys| {
                let (from, to) = around(keys, start);
                return from.zip(to);
            })
            .collect();
        let moving: Vec<(&Key, &Key)> = movements
            .iter()
            .copied()
            .filter(|(from, to)| from.moves(to, times))
            .collect();

        // The easing of the first, unless a piece of it has another shape
        let Some(&(from, to)) = moving.first().or(movements.first()) else {
            return (in_a_line(Variant::Float32(1.)), Vec::new());
        };
        let [.., weight] = &from.properties;
        let line = (Easing::LINEAR, in_a_line(weight.clone()));
        let own = if from.eases(to, start, end) {
            (from.easing, from.properties.clone())
        } else {
            line.clone()
        };
        let is_shared = moving
            .iter()
            .all(|(other, next)| other.easing == from.easing && other.eases(next, start, end));
        if is_shared || times[1].total_cmp(&times[0]).is_le() {
            return (own.1, Vec::new());
        }

        // Sources that move in different ways together may still be near it
        let between = |alpha: f64| times[0] + (times[1] - times[0]) * alpha;
        let pose = |index: usize, time: f64| {
            let poses = self.poses(index, time);
            return poses.get(part).copied().unwrap_or_default();
        };
        let (first, last) = (pose(start, times[0]), pose(end, times[1]));
        let checked = CHECKED_MOMENTS.map(|alpha| {
            let time = between(alpha);
            return (alpha, pose(self.keyframe_at(time), time));
        });
        for (easing, properties) in [own, line.clone()] {
            let astray = checked
                .iter()
                .any(|(alpha, pose)| is_astray(pose, &first.lerp(&last, easing.progress(*alpha))));
            if !astray {
                return (properties, Vec::new());
            }
        }

        // Lines between poses along the way, and right around each jump
        let steps = ((times[1] - times[0]) * BAKED_RATE)
            .ceil()
            .clamp(MIN_BAKED_STEPS, MAX_EASED_STEPS) as u32;
        let along = (1..steps).map(|step| between(f64::from(step) / f64::from(steps)));
        let jumps = moving.iter().filter_map(|(from, to)| {
            let jump = from.time + (to.time - from.time) * from.easing.step()?;
            return Some([jump - JUMP_MARGIN, jump + JUMP_MARGIN]);
        });
        let samples = along
            .chain(jumps.flatten())
            .map(|time| time as f32)
            .filter(|&time| f64::from(time) > times[0] && f64::from(time) < times[1])
            .collect();
        return (line.1, samples);
    }

    /// What each keyframe poses of the target rig's `parts`, and what those
    /// added between them do. Fails if that adds more than `most`
    fn target_poses(&self, parts: &[Sources], most: usize) -> Result<TargetPoses, AnimationError> {
        let mut posed = vec![Posed::new(); self.times.len()];
        let mut added: BTreeMap<u32, Posed> = BTreeMap::new();
        for Sources {
            part,
            own,
            carriers,
        } in parts
        {
            let keys = |names: &[&str]| -> Vec<&[Key]> {
                let tracks = names.iter().filter_map(|&name| self.tracks.get(name));
                return tracks
                    .map(Vec::as_slice)
                    .filter(|keys| !keys.is_empty())
                    .collect();
            };
            let mut followed = keys(own);
            if followed.is_empty() {
                continue;
            }
            followed.extend(keys(carriers));

            let indices = posed_keyframes(&followed);
            for (place, &start) in indices.iter().enumerate() {
                let end = indices.get(place + 1).copied();
                let (properties, samples) = self.movement(part, &followed, start, end);
                let [.., weight] = &properties;
                for time in samples {
                    // A keyframe may be there already, for other parts
                    let index = self.keyframe_at(f64::from(time));
                    let poses = if self.times[index] == f64::from(time) {
                        &mut posed[index]
                    } else {
                        added.entry(time.to_bits()).or_default()
                    };
                    poses.insert(part, in_a_line(weight.clone()));
                }
                if added.len() > most {
                    return Err(AnimationError::TooLarge);
                }
                posed[start].insert(part, properties);
            }
        }
        return Ok((posed, added));
    }

    /// Adds the target rig's poses at `time` to a keyframe, when keyframe
    /// `index` is the last one up to then
    fn write_keyframe(
        &self,
        document: &mut Document,
        keyframe: Referent,
        (index, time): (usize, f64),
        posed: &Posed,
    ) -> Result<(), AnimationError> {
        // Facial controls are the same on either rig's head
        let faces = face_controls(document, keyframe);
        let poses = (self.poses(index, time), posed);
        let head = add_tree(document, keyframe, self.target, &poses)?;
        for face in faces {
            document.set_parent(face, Some(head))?;
        }
        return Ok(());
    }
}

/// Retargets every keyframe of every KeyframeSequence in the document to
/// the `target` rig. Fails if there are no keyframes, the target is unknown,
/// or it takes more than [`MAX_POSES`] poses
///
/// A target part is posed in the keyframes that pose any part it follows,
/// and has no weight in the others, where it moves on to its next pose. Where
/// no easing follows the source parts, keyframes are added.
pub(super) fn retarget(document: &mut Document, target: Rig) -> Result<(), AnimationError> {
    let parts = match target {
        Rig::R6 => R6_SOURCES,
        Rig::R15 => R15_SOURCES,
        Rig::Unknown => return Err(AnimationError::UnknownTarget),
    };
    let most_keyframes = MAX_POSES / parts.len();
    let mut keyframe_count = 0;
    let mut old_roots = Vec::new();
    for sequence_referent in of_class(document, "KeyframeSequence") {
        let Some(sequence) = document.get(sequence_referent) else {
            continue;
        };
        let mut keyframes: Vec<(f64, Referent)> = children(document, sequence)
            .filter(|child| child.class_name == "Keyframe")
            .map(|keyframe| {
                let time = number(keyframe, "Time").unwrap_or_default();
                return (time, keyframe.referent());
            })
            .collect();
        keyframes.sort_by(|(left, _), (right, _)| left.total_cmp(right));

        // Every pose of the source rig, before any of them goes
        let (tracks, roots) = read_tracks(document, &keyframes);
        old_roots.extend(roots);
        let source = Retarget {
            target,
            times: keyframes.iter().map(|&(time, _)| time).collect(),
            tracks,
        };

        keyframe_count += keyframes.len();
        let Some(most_added) = most_keyframes.checked_sub(keyframe_count) else {
            return Err(AnimationError::TooLarge);
        };
        let (posed, added) = source.target_poses(parts, most_added)?;
        keyframe_count += added.len();

        for (index, (&(time, keyframe), posed)) in keyframes.iter().zip(&posed).enumerate() {
            source.write_keyframe(document, keyframe, (index, time), posed)?;
        }
        for (time, posed) in &added {
            let time = f32::from_bits(*time);
            let properties = [
                ("Name", Variant::String("Keyframe".to_owned())),
                ("Time", Variant::Float32(time)),
            ];
            let keyframe = add(document, "Keyframe", Some(sequence_referent), properties)?;
            let time = f64::from(time);
            let index = source.keyframe_at(time);
            source.write_keyframe(document, keyframe, (index, time), posed)?;
            keyframes.push((time, keyframe));
        }

        // Keyframes stay in order of time, as an instance goes last under the
        // parent it is given
        if !added.is_empty() {
            keyframes.sort_by(|(left, _), (right, _)| left.total_cmp(right));
            for &(_, keyframe) in &keyframes {
                document.set_parent(keyframe, Some(sequence_referent))?;
            }
        }
    }
    if keyframe_count == 0 {
        return Err(AnimationError::NoKeyframes);
    }
    document.remove_all(old_roots);
    return Ok(());
}

/// The poses that keyframes, each at its time, give each part, and the
/// referents of those at the top of their trees
fn read_tracks(document: &Document, keyframes: &[(f64, Referent)]) -> (Tracks, Vec<Referent>) {
    let mut tracks = Tracks::new();
    let mut roots = Vec::new();
    for (index, &(time, keyframe)) in keyframes.iter().enumerate() {
        for pose in document
            .get(keyframe)
            .into_iter()
            .flat_map(|keyframe| children(document, keyframe))
            .filter(|child| child.class_name == "Pose")
        {
            collect_poses(document, pose, (index, time), &mut tracks);
            roots.push(pose.referent());
        }
    }
    return (tracks, roots);
}

/// The `FaceControls` folders under a keyframe's poses
fn face_controls(document: &Document, keyframe: Referent) -> Vec<Referent> {
    return document
        .descendants(keyframe)
        .into_iter()
        .filter_map(|referent| document.get(referent))
        .filter(|instance| instance.class_name == "Folder" && name(instance) == "FaceControls")
        .filter(|folder| folder.parent() != Some(keyframe))
        .map(Instance::referent)
        .collect();
}

/// Adds every Pose with weight in a tree to `tracks`, for the keyframe with
/// this index and time. Of two poses of one part, the later counts
fn collect_poses(
    document: &Document,
    pose: &Instance,
    keyframe: (usize, f64),
    tracks: &mut Tracks,
) {
    let keys = tracks.entry(name(pose).to_owned()).or_default();
    if number(pose, "Weight").unwrap_or(1.) > 0. {
        keys.pop_if(|key| key.index == keyframe.0);
        keys.push(Key::read(pose, keyframe));
    }
    for child in children(document, pose).filter(|child| child.class_name == "Pose") {
        collect_poses(document, child, keyframe, tracks);
    }
}

/// The R6 poses that put the R6 rig's parts where these R15 poses put the
/// R15 rig's
fn r15_to_r6(poses: &BTreeMap<&str, Transform>) -> BTreeMap<&'static str, Transform> {
    let world = r15_world(poses);
    let world = |part_name: &str| world.get(part_name).copied().unwrap_or_default();

    // The torso is solved first, as the limbs hang from where it lands
    let (torso, torso_world) = solve_limb(
        world("UpperTorso"),
        joint(&R6_JOINTS, "Torso"),
        part(&R6_PARTS, "Torso"),
        TORSO_OFFSET,
    );
    let mut converted = BTreeMap::from([("Torso", torso)]);
    for (r6_part, r15_part, offset) in R6_FROM_R15 {
        let joint = joint(&R6_JOINTS, r6_part);
        let (frame, _) = solve_limb(world(r15_part), joint, torso_world, offset);
        converted.insert(r6_part, frame);
    }
    return converted;
}

/// The world transform of each part of the R15 reference rig under these
/// poses, from the root down. A part without a pose rests
fn r15_world(poses: &BTreeMap<&str, Transform>) -> BTreeMap<&'static str, Transform> {
    let mut world = BTreeMap::from([("HumanoidRootPart", part(&R15_PARTS, "HumanoidRootPart"))]);
    for part_name in R15_ORDER {
        let joint = joint(&R15_JOINTS, part_name);
        let Some(&parent) = world.get(joint.part0) else {
            continue;
        };
        let pose = poses.get(part_name).copied().unwrap_or(Transform::IDENTITY);
        world.insert(part_name, parent * joint.c0 * pose * joint.c1.inverse());
    }
    return world;
}

/// The R6 joint transform that puts an R6 limb at an R15 part's world
/// transform, moved by `offset`, and the limb's resulting world transform.
/// The world transform is carried from the R15 rig's root to the R6 rig's
fn solve_limb(
    limb_world: Transform,
    joint: &Joint,
    torso_world: Transform,
    offset: [f64; 3],
) -> (Transform, Transform) {
    let r6_root = part(&R6_PARTS, "HumanoidRootPart");
    let r15_root = part(&R15_PARTS, "HumanoidRootPart");
    let mut mapped = r6_root * r15_root.inverse() * limb_world;
    mapped.position += DVec3::from_array(offset);
    let frame = (torso_world * joint.c0).inverse() * mapped * joint.c1;
    return (frame, mapped);
}

/// The R15 poses that match these R6 poses. The R6 limbs map onto the R15
/// upper limbs, and the lower limbs, hands and feet stay at rest
fn r6_to_r15(poses: &BTreeMap<&str, Transform>) -> BTreeMap<&'static str, Transform> {
    return R15_FROM_R6
        .into_iter()
        .filter_map(|(r6_part, r15_part)| {
            let from = joint(&R6_JOINTS, r6_part);
            let to = joint(&R15_JOINTS, r15_part);
            let pose = poses.get(r6_part)?;
            Some((r15_part, map_r6_joint(*pose, from, to)))
        })
        .collect();
}

/// The R15 joint transform matching an R6 joint transform. The R6 limb's
/// pose is carried through the offsets between the two rigs' limbs and the
/// parts they hang from, measured from each rig's root
fn map_r6_joint(transform: Transform, from: &Joint, to: &Joint) -> Transform {
    let r6_root = part(&R6_PARTS, "HumanoidRootPart");
    let r15_root = part(&R15_PARTS, "HumanoidRootPart");
    let relative = |root: Transform, frame: Transform| root.inverse() * frame;

    // How the R15 limb sits relative to the R6 limb
    let from_limb = relative(r6_root, part(&R6_PARTS, from.part1));
    let to_limb = relative(r15_root, part(&R15_PARTS, to.part1));
    let posed = from.c0 * (from.c1 * transform).inverse() * relative(from_limb, to_limb);

    // How the R15 limb's parent sits relative to the R6 limb's
    let from_parent = relative(r6_root, part(&R6_PARTS, from.part0));
    let to_parent = relative(r15_root, part(&R15_PARTS, to.part0));
    let parent_offset = relative(from_parent, to_parent);
    return to.c1.inverse() * posed.inverse() * parent_offset * to.c0;
}

/// The transforms of a rig's parts, and the properties of those posed
type Poses<'a> = (BTreeMap<&'static str, Transform>, &'a Posed);

/// Adds the pose tree of a rig under a keyframe. Returns the head's pose
fn add_tree(
    document: &mut Document,
    keyframe: Referent,
    rig: Rig,
    poses: &Poses<'_>,
) -> Result<Referent, AnimationError> {
    return match rig {
        Rig::R6 => add_r6_tree(document, keyframe, poses),
        _ => add_r15_tree(document, keyframe, poses),
    };
}

/// Adds an R6 pose tree under a keyframe: the root, the torso under it, and
/// the head and limbs under the torso. Returns the
/// head's pose
fn add_r6_tree(
    document: &mut Document,
    keyframe: Referent,
    poses: &Poses<'_>,
) -> Result<Referent, AnimationError> {
    let root = add_pose(document, keyframe, "HumanoidRootPart", poses)?;
    let torso = add_pose(document, root, "Torso", poses)?;
    let head = add_pose(document, torso, "Head", poses)?;
    for limb in ["Left Arm", "Right Arm", "Left Leg", "Right Leg"] {
        add_pose(document, torso, limb, poses)?;
    }
    return Ok(head);
}

/// Adds an R15 pose tree under a keyframe, from the root through each limb
/// to its hand or foot. Returns the head's pose
fn add_r15_tree(
    document: &mut Document,
    keyframe: Referent,
    poses: &Poses<'_>,
) -> Result<Referent, AnimationError> {
    let root = add_pose(document, keyframe, "HumanoidRootPart", poses)?;
    let lower_torso = add_pose(document, root, "LowerTorso", poses)?;
    let upper_torso = add_pose(document, lower_torso, "UpperTorso", poses)?;
    let head = add_pose(document, upper_torso, "Head", poses)?;

    for side in ["Left", "Right"] {
        let mut parent = upper_torso;
        for segment in ["UpperArm", "LowerArm", "Hand"] {
            parent = add_pose(document, parent, &format!("{side}{segment}"), poses)?;
        }
        let mut parent = lower_torso;
        for segment in ["UpperLeg", "LowerLeg", "Foot"] {
            parent = add_pose(document, parent, &format!("{side}{segment}"), poses)?;
        }
    }
    return Ok(head);
}

/// Adds the Pose of a part under `parent`, without weight if it isn't posed
fn add_pose(
    document: &mut Document,
    parent: Referent,
    part_name: &str,
    (frames, properties): &Poses<'_>,
) -> Result<Referent, AnimationError> {
    let frame = frames.get(part_name).copied().unwrap_or_default();
    let [direction, style, weight] = properties
        .get(part_name)
        .cloned()
        .unwrap_or_else(|| in_a_line(Variant::Float32(0.)));
    let properties = [
        ("Name", Variant::String(part_name.to_owned())),
        ("CFrame", frame.into()),
        ("EasingDirection", direction),
        ("EasingStyle", style),
        ("Weight", weight),
    ];
    return add(document, "Pose", Some(parent), properties);
}

/// A reference rig part's world transform
fn part(parts: &[(&str, Transform)], part_name: &str) -> Transform {
    return parts
        .iter()
        .find(|(name, _)| *name == part_name)
        .map_or(Transform::IDENTITY, |(_, frame)| *frame);
}

/// The reference rig joint that moves a part. Every part the converters
/// look up has one
fn joint<'a>(joints: &'a [Joint], part1: &str) -> &'a Joint {
    return joints
        .iter()
        .find(|joint| joint.part1 == part1)
        .unwrap_or(&joints[0]);
}
