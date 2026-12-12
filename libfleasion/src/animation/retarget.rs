//! Retargeting keyframes between the R6 and R15 rigs. Each keyframe is
//! posed on a reference rig of the source kind, and the target rig's joints
//! are solved to put its parts where the source parts ended up. R15 to R6
//! follows Drone's animation converter plugin, R6 to R15 andy_wirus's 6to15
//! plugin, and the reference rigs come from the former

use std::collections::BTreeMap;

use glam::DVec3;

use super::{AnimationError, Rig, add, children, name, of_class};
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

/// The R15 part each R6 limb follows, the part to fall back on, and the
/// offset that lines the R6 limb up with it
const R6_FROM_R15: [(&str, &str, &str, [f64; 3]); 5] = [
    (
        "Right Arm",
        "RightLowerArm",
        "RightUpperArm",
        [0., 0.224, 0.],
    ),
    ("Left Arm", "LeftLowerArm", "LeftUpperArm", [0., 0.224, 0.]),
    (
        "Right Leg",
        "RightLowerLeg",
        "RightUpperLeg",
        [0., 0.201, 0.],
    ),
    ("Left Leg", "LeftLowerLeg", "LeftUpperLeg", [0., 0.201, 0.]),
    ("Head", "Head", "Head", [0.; 3]),
];

/// How far the R6 torso sits below the R15 upper torso it follows
const TORSO_OFFSET: [f64; 3] = [0., -0.2, 0.];

/// The R15 part each R6 part maps onto
const R15_FROM_R6: [(&str, &str); 6] = [
    ("Torso", "LowerTorso"),
    ("Head", "Head"),
    ("Left Arm", "LeftUpperArm"),
    ("Right Arm", "RightUpperArm"),
    ("Left Leg", "LeftUpperLeg"),
    ("Right Leg", "RightUpperLeg"),
];

/// A pose's transform and the easing it reaches it with
#[derive(Clone)]
struct Pose {
    /// The transform relative to the joint's rest pose
    frame: Transform,
    /// The `EasingDirection`, `EasingStyle` and `Weight` values
    easing: [Variant; 3],
}

impl Pose {
    /// An identity pose with linear easing and full weight
    fn rest() -> Self {
        return Self {
            frame: Transform::IDENTITY,
            easing: [
                Variant::Enum(EnumValue { value: 0 }),
                Variant::Enum(EnumValue { value: 0 }),
                Variant::Float32(1.),
            ],
        };
    }

    /// The pose a Pose instance holds, with defaults for missing values
    fn read(instance: &Instance) -> Self {
        let frame = match instance.properties.get("CFrame") {
            Some(Variant::CFrame(frame)) => Transform::from(frame),
            _ => Transform::IDENTITY,
        };
        let property = |property: &str, default: Variant| {
            instance
                .properties
                .get(property)
                .cloned()
                .unwrap_or(default)
        };
        return Self {
            frame,
            easing: [
                property("EasingDirection", Variant::Enum(EnumValue { value: 0 })),
                property("EasingStyle", Variant::Enum(EnumValue { value: 0 })),
                property("Weight", Variant::Float32(1.)),
            ],
        };
    }
}

/// Builds a keyframe's new pose tree from the source rig's poses
type Rebuild = fn(&mut Document, Referent, &BTreeMap<String, Pose>) -> Result<(), AnimationError>;

/// Retargets every keyframe of every KeyframeSequence in the document to
/// the `target` rig. Fails if there are no keyframes, or the target is
/// unknown
pub(super) fn retarget(document: &mut Document, target: Rig) -> Result<(), AnimationError> {
    let rebuild: Rebuild = match target {
        Rig::R6 => |document, keyframe, poses| add_r6_tree(document, keyframe, &r15_to_r6(poses)),
        Rig::R15 => |document, keyframe, poses| add_r15_tree(document, keyframe, &r6_to_r15(poses)),
        Rig::Unknown => return Err(AnimationError::UnknownTarget),
    };
    let keyframes: Vec<Referent> = of_class(document, "KeyframeSequence")
        .into_iter()
        .filter_map(|sequence| document.get(sequence))
        .flat_map(|sequence| children(document, sequence))
        .filter(|child| child.class_name == "Keyframe")
        .map(Instance::referent)
        .collect();
    if keyframes.is_empty() {
        return Err(AnimationError::NoKeyframes);
    }

    for keyframe in keyframes {
        // The source poses by part, then the keyframe's old pose tree goes
        let mut poses = BTreeMap::new();
        let mut old_roots = Vec::new();
        if let Some(instance) = document.get(keyframe) {
            for root in children(document, instance).filter(|child| child.class_name == "Pose") {
                collect_poses(document, root, &mut poses);
                old_roots.push(root.referent());
            }
        }
        for root in old_roots {
            document.remove(root);
        }
        rebuild(document, keyframe, &poses)?;
    }
    return Ok(());
}

/// Adds every Pose in a tree to `poses`, by part name
fn collect_poses(document: &Document, pose: &Instance, poses: &mut BTreeMap<String, Pose>) {
    poses.insert(name(pose).to_owned(), Pose::read(pose));
    for child in children(document, pose).filter(|child| child.class_name == "Pose") {
        collect_poses(document, child, poses);
    }
}

/// The R6 poses that put the R6 rig's parts where these R15 poses put the
/// R15 rig's
fn r15_to_r6(poses: &BTreeMap<String, Pose>) -> BTreeMap<&'static str, Pose> {
    let easing = |part: &str| poses.get(part).map(|pose| pose.easing.clone());
    let frames: BTreeMap<&str, Transform> = poses
        .iter()
        .map(|(part, pose)| (part.as_str(), pose.frame))
        .collect();
    let world = r15_world(&frames);
    let mut converted = BTreeMap::new();
    if let Some(root_easing) = easing("HumanoidRootPart") {
        converted.insert(
            "HumanoidRootPart",
            Pose {
                frame: Transform::IDENTITY,
                easing: root_easing,
            },
        );
    }

    // The torso is solved first, as the limbs hang from where it lands
    let mut torso_world = part(&R6_PARTS, "Torso");
    if let Some(&upper_torso) = world.get("UpperTorso") {
        let (frame, mapped) = solve_limb(
            upper_torso,
            joint(&R6_JOINTS, "Torso"),
            torso_world,
            TORSO_OFFSET,
        );
        torso_world = mapped;
        let torso_easing = easing("UpperTorso").or_else(|| easing("LowerTorso"));
        converted.insert(
            "Torso",
            Pose {
                frame,
                easing: torso_easing.unwrap_or(Pose::rest().easing),
            },
        );
    }

    for (r6_part, preferred, fallback, offset) in R6_FROM_R15 {
        let Some((source, &limb_world)) = [preferred, fallback]
            .into_iter()
            .find_map(|candidate| world.get_key_value(candidate))
        else {
            continue;
        };
        let (frame, _) = solve_limb(limb_world, joint(&R6_JOINTS, r6_part), torso_world, offset);
        converted.insert(
            r6_part,
            Pose {
                frame,
                easing: easing(source).unwrap_or(Pose::rest().easing),
            },
        );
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
fn r6_to_r15(poses: &BTreeMap<String, Pose>) -> BTreeMap<&'static str, Pose> {
    let mut converted = BTreeMap::new();
    if let Some(root) = poses.get("HumanoidRootPart") {
        converted.insert(
            "HumanoidRootPart",
            Pose {
                frame: Transform::IDENTITY,
                easing: root.easing.clone(),
            },
        );
    }
    for (r6_part, r15_part) in R15_FROM_R6 {
        if let Some(pose) = poses.get(r6_part) {
            let frame = map_r6_joint(
                pose.frame,
                joint(&R6_JOINTS, r6_part),
                joint(&R15_JOINTS, r15_part),
            );
            converted.insert(
                r15_part,
                Pose {
                    frame,
                    easing: pose.easing.clone(),
                },
            );
        }
    }
    return converted;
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

/// Adds an R6 pose tree under a keyframe: the root, the torso under it, and
/// the head and limbs under the torso. Parts without a pose rest
fn add_r6_tree(
    document: &mut Document,
    keyframe: Referent,
    poses: &BTreeMap<&str, Pose>,
) -> Result<(), AnimationError> {
    let root = add_pose(document, keyframe, "HumanoidRootPart", poses)?;
    let torso = add_pose(document, root, "Torso", poses)?;
    for limb in ["Head", "Left Arm", "Right Arm", "Left Leg", "Right Leg"] {
        add_pose(document, torso, limb, poses)?;
    }
    return Ok(());
}

/// Adds an R15 pose tree under a keyframe, from the root through each limb
/// to its hand or foot. Parts without a pose rest
fn add_r15_tree(
    document: &mut Document,
    keyframe: Referent,
    poses: &BTreeMap<&str, Pose>,
) -> Result<(), AnimationError> {
    let root = add_pose(document, keyframe, "HumanoidRootPart", poses)?;
    let lower_torso = add_pose(document, root, "LowerTorso", poses)?;
    let upper_torso = add_pose(document, lower_torso, "UpperTorso", poses)?;
    add_pose(document, upper_torso, "Head", poses)?;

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
    return Ok(());
}

/// Adds the Pose of a part under `parent`, at rest if `poses` has none
fn add_pose(
    document: &mut Document,
    parent: Referent,
    part_name: &str,
    poses: &BTreeMap<&str, Pose>,
) -> Result<Referent, AnimationError> {
    let pose = poses.get(part_name).cloned().unwrap_or_else(Pose::rest);
    let [direction, style, weight] = pose.easing;
    let properties = [
        ("Name", Variant::String(part_name.to_owned())),
        ("CFrame", pose.frame.into()),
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
