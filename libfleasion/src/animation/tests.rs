use std::f64::consts::FRAC_PI_2;

use glam::DVec3;

use super::{
    AnimationError, Playback, Rig, convert_rig, detect_rig, keyframes, to_curves, to_keyframes,
};
use crate::rbx::{self, Document, Referent, Variant, Vector3};
use crate::transform::Transform;

type TestResult = Result<(), Box<dyn std::error::Error>>;

/// A keyframe's time, a part's name and its pose there
type PoseAt = (f64, String, Transform);

/// Adds an instance with a name and these properties
fn add(
    document: &mut Document,
    class_name: &str,
    instance_name: &str,
    parent: Option<Referent>,
    properties: Vec<(&str, Variant)>,
) -> Result<Referent, Box<dyn std::error::Error>> {
    let referent = document.insert(class_name, parent)?;
    let instance = document.get_mut(referent).ok_or("missing instance")?;
    instance
        .properties
        .insert("Name".to_owned(), Variant::String(instance_name.to_owned()));
    for (property, value) in properties {
        instance.properties.insert(property.to_owned(), value);
    }
    return Ok(referent);
}

/// A `ValuesAndTimes` payload with these keys, as ticks and values
fn float_curve(keys: &[(u32, f32)]) -> Variant {
    let count = keys.len() as u32;
    let mut data = Vec::new();
    data.extend(2u32.to_le_bytes());
    data.extend(count.to_le_bytes());
    for &(_, value) in keys {
        data.extend([1, 0]);
        data.extend(value.to_le_bytes());
        data.extend([0; 8]);
    }
    data.extend(1u32.to_le_bytes());
    data.extend(count.to_le_bytes());
    for &(tick, _) in keys {
        data.extend(tick.to_le_bytes());
    }
    return Variant::BinaryString(data);
}

/// A KeyframeSequence with a keyframe at each time, posing each part with
/// the same transform
fn sequence(
    parts: &[&str],
    times: &[f32],
    frame: Transform,
) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let mut document = Document::new();
    let sequence = add(&mut document, "KeyframeSequence", "Walk", None, vec![])?;
    for &time in times {
        let keyframe = add(
            &mut document,
            "Keyframe",
            "Keyframe",
            Some(sequence),
            vec![("Time", Variant::Float32(time))],
        )?;
        let root = add(
            &mut document,
            "Pose",
            "HumanoidRootPart",
            Some(keyframe),
            vec![],
        )?;
        for &part in parts {
            add(
                &mut document,
                "Pose",
                part,
                Some(root),
                vec![("CFrame", frame.into()), ("Weight", Variant::Float32(1.))],
            )?;
        }
    }
    return Ok(rbx::binary::encode(&document));
}

/// The poses of every Pose in a document, by part name and time
fn poses(data: &[u8]) -> Result<Vec<PoseAt>, Box<dyn std::error::Error>> {
    let document = rbx::decode(data)?;
    let mut found = Vec::new();
    for keyframe in document
        .instances()
        .filter(|instance| instance.class_name == "Keyframe")
    {
        let time = super::number(keyframe, "Time").unwrap_or_default();
        for referent in document.descendants(keyframe.referent()) {
            let pose = document.get(referent).ok_or("missing pose")?;
            if let (true, Some(Variant::CFrame(frame))) =
                (pose.class_name == "Pose", pose.properties.get("CFrame"))
            {
                found.push((time, super::name(pose).to_owned(), Transform::from(frame)));
            }
        }
    }
    return Ok(found);
}

fn assert_close(left: &Transform, right: &Transform) {
    for (a, b) in left.components().iter().zip(right.components()) {
        assert!((a - b).abs() < 1e-4, "{left:?} != {right:?}");
    }
}

#[test]
fn euler_angles_round_trip_including_gimbal_lock() {
    for angles in [
        [0.3, -0.7, 1.1],
        [0.4, FRAC_PI_2, 0.],
        [-0.9, -FRAC_PI_2, 0.],
    ] {
        let frame = Transform::from_euler_xyz(DVec3::ZERO, angles);
        let rebuilt = Transform::from_euler_xyz(DVec3::ZERO, frame.euler_xyz());
        assert_close(&frame, &rebuilt);
    }
}

#[test]
fn rigs_are_detected_from_pose_names() -> TestResult {
    let pose = Transform::IDENTITY;
    let r6 = sequence(&["Torso", "Left Arm"], &[0., 1.], pose)?;
    let r15 = sequence(&["UpperTorso", "LeftUpperArm"], &[0., 1.], pose)?;
    let tool = sequence(&["Left Arm", "Handle"], &[0., 1.], pose)?;
    assert_eq!(detect_rig(&r6, true), Rig::R6);
    assert_eq!(detect_rig(&r15, true), Rig::R15);
    assert_eq!(detect_rig(&tool, true), Rig::Unknown);
    assert_eq!(detect_rig(&tool, false), Rig::R6);
    assert_eq!(detect_rig(b"<roblox>", true), Rig::Unknown);
    return Ok(());
}

#[test]
fn sparse_tracks_are_filled_between_and_beyond_their_keys() -> TestResult {
    let mut document = Document::new();
    let sequence = add(&mut document, "KeyframeSequence", "Walk", None, vec![])?;
    let start = Transform::from_components([0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1.]);
    let end = Transform::from_components([2., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1.]);
    for (time, weight, frame) in [
        (0., 0., start),
        (1., 1., start),
        (2., 0., end),
        (3., 1., end),
    ] {
        let keyframe = add(
            &mut document,
            "Keyframe",
            "Keyframe",
            Some(sequence),
            vec![("Time", Variant::Float32(time))],
        )?;
        let properties = vec![
            ("CFrame", frame.into()),
            ("Weight", Variant::Float32(weight)),
        ];
        add(&mut document, "Pose", "Head", Some(keyframe), properties)?;

        // The torso is keyed throughout, so every keyframe poses something
        let properties = vec![("CFrame", start.into()), ("Weight", Variant::Float32(1.))];
        add(&mut document, "Pose", "Torso", Some(keyframe), properties)?;
    }

    let keyframes = keyframes(&rbx::binary::encode(&document))?;
    let x: Vec<f64> = keyframes
        .iter()
        .map(|keyframe| keyframe.poses["Head"].position.x)
        .collect();
    assert_eq!(x, [0., 0., 1., 2.]);
    return Ok(());
}

#[test]
fn curves_become_keyframes_with_each_axis_interpolated() -> TestResult {
    let mut document = Document::new();
    let animation = add(
        &mut document,
        "CurveAnimation",
        "Wave",
        None,
        vec![("Loop", Variant::Bool(true))],
    )?;
    let root = add(
        &mut document,
        "Folder",
        "HumanoidRootPart",
        Some(animation),
        vec![],
    )?;
    let head = add(&mut document, "Folder", "Head", Some(root), vec![])?;
    let position = add(
        &mut document,
        "Vector3Curve",
        "Position",
        Some(head),
        vec![],
    )?;
    let x_keys = float_curve(&[(0, 0.), (2400, 2.)]);
    add(
        &mut document,
        "FloatCurve",
        "X",
        Some(position),
        vec![("ValuesAndTimes", x_keys)],
    )?;
    let y_keys = float_curve(&[(1200, 5.)]);
    add(
        &mut document,
        "FloatCurve",
        "Y",
        Some(position),
        vec![("ValuesAndTimes", y_keys)],
    )?;

    // A facial control and a marker between the keys
    let face = add(
        &mut document,
        "Folder",
        "FaceControls",
        Some(animation),
        vec![],
    )?;
    let jaw_keys = float_curve(&[(0, 0.25)]);
    add(
        &mut document,
        "FloatCurve",
        "JawDrop",
        Some(face),
        vec![("ValuesAndTimes", jaw_keys)],
    )?;
    let mut markers = Vec::new();
    for word in [2u32, 1] {
        markers.extend(word.to_le_bytes());
    }
    markers.extend(b"step\0");
    for word in [1u32, 1, 600] {
        markers.extend(word.to_le_bytes());
    }
    add(
        &mut document,
        "MarkerCurve",
        "Footstep",
        Some(animation),
        vec![("ValuesAndTimes", Variant::BinaryString(markers))],
    )?;

    let converted = rbx::decode(&to_keyframes(&rbx::binary::encode(&document))?)?;
    let sequence = converted.roots().next().ok_or("no sequence")?;
    assert_eq!(sequence.class_name, "KeyframeSequence");
    assert_eq!(sequence.properties.get("Loop"), Some(&Variant::Bool(true)));
    assert_eq!(sequence.children().len(), 4);

    // The head is posed at every key, with X and Y interpolated apart
    let head_x: Vec<(f64, f64, f64)> = poses(&rbx::xml::encode(&converted))?
        .into_iter()
        .filter(|(_, part, _)| part == "Head")
        .map(|(time, _, frame)| (time, frame.position.x, frame.position.y))
        .collect();
    assert_eq!(head_x, [(0., 0., 5.), (0.5, 1., 5.), (1., 2., 5.)]);

    let marker = converted
        .instances()
        .find(|instance| instance.class_name == "KeyframeMarker")
        .ok_or("no marker")?;
    assert_eq!(
        marker.properties.get("Value"),
        Some(&Variant::String("step".to_owned()))
    );
    let jaw = converted
        .instances()
        .find(|instance| instance.class_name == "NumberPose")
        .ok_or("no facial pose")?;
    assert_eq!(jaw.properties.get("Value"), Some(&Variant::Float64(0.25)));
    return Ok(());
}

#[test]
fn keyframes_survive_a_round_trip_through_curves() -> TestResult {
    let frame = Transform::from_euler_xyz(DVec3::new(1., -2., 0.5), [0.2, -0.4, 0.9]);
    let original = sequence(&["Head", "Torso"], &[0., 0.5], frame)?;
    let round_trip = to_keyframes(&to_curves(&original, None)?)?;
    let poses = poses(&round_trip)?;
    assert_eq!(
        poses.iter().filter(|(_, part, _)| part == "Head").count(),
        2
    );
    for (_, part, pose) in poses
        .iter()
        .filter(|(_, part, _)| part != "HumanoidRootPart")
    {
        assert!(part == "Head" || part == "Torso");
        assert_close(pose, &frame);
    }
    return Ok(());
}

#[test]
fn retargeting_rebuilds_the_target_pose_tree() -> TestResult {
    let r15 = sequence(&["UpperTorso", "LeftUpperArm"], &[0.], Transform::IDENTITY)?;
    let r6 = convert_rig(&r15, Rig::R6)?;
    let names: Vec<String> = poses(&r6)?.into_iter().map(|(_, part, _)| part).collect();
    assert_eq!(names.len(), 7);
    assert!(
        names
            .iter()
            .all(|part| super::PLAYER_PARTS.contains(&part.as_str()))
    );
    assert_eq!(detect_rig(&r6, true), Rig::R6);

    // A rest pose stays at rest both ways
    let r6 = sequence(&["Torso", "Left Arm"], &[0.], Transform::IDENTITY)?;
    let r15 = convert_rig(&r6, Rig::R15)?;
    assert_eq!(poses(&r15)?.len(), 16);
    for (_, _, pose) in poses(&r15)? {
        assert_close(&pose, &Transform::IDENTITY);
    }
    return Ok(());
}

#[test]
fn curves_keep_markers_facial_controls_and_parts_posed_later() -> TestResult {
    let mut document = Document::new();
    let sequence = add(&mut document, "KeyframeSequence", "Wave", None, vec![])?;
    for time in [0f32, 0.5] {
        let keyframe = add(
            &mut document,
            "Keyframe",
            "Keyframe",
            Some(sequence),
            vec![("Time", Variant::Float32(time))],
        )?;
        let root = add(
            &mut document,
            "Pose",
            "HumanoidRootPart",
            Some(keyframe),
            vec![],
        )?;
        let torso = add(&mut document, "Pose", "Torso", Some(root), vec![])?;
        let head = add(&mut document, "Pose", "Head", Some(torso), vec![])?;
        let face = add(&mut document, "Folder", "FaceControls", Some(head), vec![])?;
        add(
            &mut document,
            "NumberPose",
            "JawDrop",
            Some(face),
            vec![("Value", Variant::Float64(f64::from(time) * 2.))],
        )?;

        // An arm only the second keyframe poses, and an event there
        if time > 0. {
            add(&mut document, "Pose", "Left Arm", Some(torso), vec![])?;
            add(
                &mut document,
                "KeyframeMarker",
                "Footstep",
                Some(keyframe),
                vec![("Value", Variant::String("left".to_owned()))],
            )?;
        }
    }

    let curves = rbx::decode(&to_curves(&rbx::binary::encode(&document), None)?)?;
    let class_named = |class_name: &str, instance_name: &str| {
        curves.instances().any(|instance| {
            instance.class_name == class_name && super::name(instance) == instance_name
        })
    };
    assert!(class_named("MarkerCurve", "Footstep"));
    assert!(class_named("FloatCurve", "JawDrop"));
    assert!(class_named("Folder", "Left Arm"));

    // Back as keyframes, each comes out where it went in
    let keyframes = rbx::decode(&to_keyframes(&rbx::binary::encode(&curves))?)?;
    let marker = keyframes
        .instances()
        .find(|instance| instance.class_name == "KeyframeMarker")
        .ok_or("no marker")?;
    assert_eq!(super::name(marker), "Footstep");
    assert_eq!(
        marker.properties.get("Value"),
        Some(&Variant::String("left".to_owned()))
    );
    let marker_time = marker
        .parent()
        .and_then(|keyframe| keyframes.get(keyframe))
        .and_then(|keyframe| super::number(keyframe, "Time"));
    assert_eq!(marker_time, Some(0.5));
    let jaw: Vec<f64> = keyframes
        .instances()
        .filter(|instance| instance.class_name == "NumberPose")
        .filter_map(|instance| super::number(instance, "Value"))
        .collect();
    assert_eq!(jaw, [0., 1.]);
    let arm_times: Vec<f64> = poses(&rbx::xml::encode(&keyframes))?
        .into_iter()
        .filter(|(_, part, _)| part == "Left Arm")
        .map(|(time, _, _)| time)
        .collect();
    assert!(arm_times.contains(&0.5));
    return Ok(());
}

#[test]
fn curves_for_a_rig_retarget_only_the_other_rig() -> TestResult {
    let r6 = sequence(&["Torso", "Left Arm"], &[0., 1.], Transform::IDENTITY)?;
    assert_eq!(detect_rig(&to_curves(&r6, Some(Rig::R15))?, true), Rig::R15);
    assert_eq!(detect_rig(&to_curves(&r6, Some(Rig::R6))?, true), Rig::R6);

    // An animation of no player rig is converted as it is
    let tool = sequence(&["Handle"], &[0., 1.], Transform::IDENTITY)?;
    assert_eq!(to_curves(&tool, Some(Rig::R15))?, to_curves(&tool, None)?);

    // Curves that need no retargeting keep their own keys
    let curves = to_curves(&r6, None)?;
    assert_eq!(
        to_curves(&curves, Some(Rig::R6))?,
        to_curves(&curves, None)?
    );
    return Ok(());
}

#[test]
fn documents_without_animations_are_refused() -> TestResult {
    let mut document = Document::new();
    add(&mut document, "Model", "Model", None, vec![])?;
    let data = rbx::binary::encode(&document);
    assert_eq!(to_curves(&data, None), Err(AnimationError::NoAnimation));
    assert_eq!(
        convert_rig(&data, Rig::R6),
        Err(AnimationError::NoAnimation)
    );

    let empty = sequence(&[], &[], Transform::IDENTITY)?;
    assert_eq!(
        convert_rig(&empty, Rig::R6),
        Err(AnimationError::NoKeyframes)
    );
    assert_eq!(
        convert_rig(&empty, Rig::Unknown),
        Err(AnimationError::UnknownTarget)
    );
    return Ok(());
}

/// A rig of a torso, at the origin, with an arm hung from it one stud to
/// the right by a Motor6D
fn arm_rig() -> Result<Document, Box<dyn std::error::Error>> {
    let mut document = Document::new();
    let model = add(&mut document, "Model", "Rig", None, vec![])?;
    let size = Variant::Vector3(rbx::Vector3 {
        x: 2.,
        y: 2.,
        z: 1.,
    });
    let torso = add(
        &mut document,
        "Part",
        "Torso",
        Some(model),
        vec![
            ("Size", size.clone()),
            ("CFrame", Transform::IDENTITY.into()),
        ],
    )?;
    let at_arm = Transform {
        position: DVec3::new(1., 0., 0.),
        ..Transform::IDENTITY
    };
    let arm = add(
        &mut document,
        "Part",
        "Left Arm",
        Some(model),
        vec![
            ("size", size),
            ("CFrame", at_arm.into()),
            (
                "Color3uint8",
                Variant::Color3uint8(rbx::Color3uint8 { r: 255, g: 0, b: 0 }),
            ),
        ],
    )?;
    add(
        &mut document,
        "Motor6D",
        "Left Shoulder",
        Some(torso),
        vec![
            ("Part0", Variant::Ref(Some(torso))),
            ("Part1", Variant::Ref(Some(arm))),
            ("C0", at_arm.into()),
            ("C1", Transform::IDENTITY.into()),
        ],
    )?;
    return Ok(document);
}

#[test]
fn playback_hangs_parts_from_their_joints() -> TestResult {
    let raised = Transform {
        position: DVec3::new(0., 1., 0.),
        ..Transform::IDENTITY
    };
    let animation = keyframes(&sequence(&["Left Arm"], &[0., 2.], raised)?)?;
    let rig = arm_rig()?;
    let playback = Playback::new(animation.clone(), Some(&rig))?;
    assert_eq!(playback.rig(), Rig::R6);
    assert_eq!(playback.duration(), 2.);
    let names: Vec<&str> = playback
        .parts()
        .iter()
        .map(|part| part.name.as_str())
        .collect();
    assert_eq!(names, ["Torso", "Left Arm"]);
    assert_eq!(
        playback.parts()[1].size,
        Vector3 {
            x: 2.,
            y: 2.,
            z: 1.
        }
    );

    // The torso roots the rig and stays put, and the arm takes its pose
    let [torso, arm] = playback.transforms(1.)[..] else {
        return Err("two parts".into());
    };
    assert_eq!(torso, Transform::IDENTITY);
    assert_eq!(arm.position, DVec3::new(1., 1., 0.));

    // Without a rig, each posed part is a loose block
    let blocks = Playback::new(animation, None)?;
    assert_eq!(blocks.rig(), Rig::Unknown);
    assert_eq!(blocks.parts().len(), 1);
    assert!(matches!(
        Playback::new(Vec::new(), Some(&rig)),
        Err(AnimationError::NoKeyframes)
    ));
    return Ok(());
}

#[test]
fn playback_interpolates_between_keyframes() -> TestResult {
    let mut animation = keyframes(&sequence(&["Left Arm"], &[0.], Transform::IDENTITY)?)?;
    let turned = Transform::from_euler_xyz(DVec3::new(0., 2., 0.), [0., FRAC_PI_2, 0.]);
    animation.extend(keyframes(&sequence(&["Left Arm"], &[1.], turned)?)?);
    let playback = Playback::new(animation, None)?;

    // Halfway, the arm is halfway up and turned by half the angle
    let halfway = playback.transforms(0.5)[0];
    let rest = Transform {
        position: DVec3::new(-3., 0., 0.),
        ..Transform::IDENTITY
    };
    let expected =
        rest * Transform::from_euler_xyz(DVec3::new(0., 1., 0.), [0., FRAC_PI_2 / 2., 0.]);
    assert!(halfway.position.abs_diff_eq(expected.position, 1e-9));
    assert!(halfway.rotation.abs_diff_eq(expected.rotation, 1e-9));

    // Past either end, the nearest keyframe holds
    assert_eq!(playback.transforms(-1.), playback.transforms(0.));
    assert_eq!(playback.transforms(9.), playback.transforms(1.));
    return Ok(());
}

#[test]
fn playback_poses_the_built_in_rigs_with_their_meshes() -> TestResult {
    for (rig, posed, body_parts) in [(Rig::R6, "Left Arm", 6), (Rig::R15, "LeftUpperArm", 15)] {
        let playback = Playback::read(&sequence(&[posed], &[0., 1.], Transform::IDENTITY)?)?;
        assert_eq!(playback.rig(), rig);
        let part = |name: &str| playback.parts().iter().find(|part| part.name == name);

        // Every body part has its mesh, more than a box's twelve triangles
        let meshed = playback
            .parts()
            .iter()
            .filter(|part| part.geometry.triangle_count() > 12)
            .count();
        assert_eq!(meshed, body_parts, "{rig:?}");
        assert!(part(posed).is_some_and(|part| part.transparency == 0.));

        // The root part is invisible in Roblox, and drawn as a box of its size
        let root = part("HumanoidRootPart").ok_or("a root part")?;
        assert_eq!(root.transparency, 1.);
        assert_eq!(root.geometry.triangle_count(), 12);
        assert_eq!(playback.transforms(0.5).len(), playback.parts().len());
    }

    // Loose blocks are boxes, and the root's is see-through as in a player rig
    let blocks = Playback::read(&sequence(
        &["HumanoidRootPart", "Sword"],
        &[0.],
        Transform::IDENTITY,
    )?)?;
    assert_eq!(blocks.rig(), Rig::Unknown);
    assert!(
        blocks
            .parts()
            .iter()
            .all(|part| part.geometry.triangle_count() == 12)
    );
    let transparency: Vec<(&str, f32)> = blocks
        .parts()
        .iter()
        .map(|part| (part.name.as_str(), part.transparency))
        .collect();
    assert_eq!(transparency, [("HumanoidRootPart", 1.), ("Sword", 0.)]);
    return Ok(());
}

#[test]
fn baked_rigs_match_their_sources() -> TestResult {
    let baked = super::rig_baking::bake()?;
    if std::env::var_os("FLEASION_BAKE_RIGS").is_some() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/src/animation/rigs/baked_rigs.bin"
        );
        std::fs::write(path, &baked)?;
        return Ok(());
    }
    assert!(
        baked == super::rigs::BAKED,
        "rigs/baked_rigs.bin is out of date: bake it again with FLEASION_BAKE_RIGS=1 cargo test baked_rigs"
    );
    return Ok(());
}

#[test]
fn built_in_rigs_load_as_their_sources_read() -> TestResult {
    for rig in [Rig::R6, Rig::R15] {
        let (meshes, skeleton) = super::rig_baking::sources(rig)?;
        assert_eq!(
            super::rigs::skeleton(rig),
            Some(&skeleton),
            "{rig:?} skeleton"
        );
        for (name, mesh) in &meshes {
            assert_eq!(
                super::rigs::part_mesh(rig, name).as_ref(),
                Some(mesh),
                "{rig:?} {name}"
            );
        }
    }
    assert!(super::rigs::skeleton(Rig::Unknown).is_none());
    return Ok(());
}

#[test]
fn parts_keep_their_colors_apart_from_their_meshes() -> TestResult {
    let animation = keyframes(&sequence(&["Left Arm"], &[0.], Transform::IDENTITY)?)?;
    let default = rbx::Color3 {
        r: 163. / 255.,
        g: 162. / 255.,
        b: 165. / 255.,
    };

    // A rig's parts take their colors from its model, or Roblox's default
    let playback = Playback::new(animation.clone(), Some(&arm_rig()?))?;
    let colors: Vec<rbx::Color3> = playback.parts().iter().map(|part| part.color).collect();
    assert_eq!(
        colors,
        [
            default,
            rbx::Color3 {
                r: 1.,
                g: 0.,
                b: 0.
            }
        ]
    );

    // The built-in rigs are Roblox's grey, on white meshes
    let grey = rbx::Color3 {
        r: 127. / 255.,
        g: 127. / 255.,
        b: 127. / 255.,
    };
    let built_in = Playback::on_built_in_rig(animation.clone())?;
    for part in built_in.parts() {
        let expected = if part.name == "HumanoidRootPart" {
            default
        } else {
            grey
        };
        assert_eq!(part.color, expected, "{}", part.name);
        assert!(
            part.geometry.colors().iter().all(|&channel| channel == 1.),
            "{}",
            part.name
        );
    }

    // Loose blocks have the default
    let blocks = Playback::new(animation, None)?;
    assert!(blocks.parts().iter().all(|part| part.color == default));
    return Ok(());
}

/// A Constant, Linear or Cubic curve key, as its byte in `ValuesAndTimes`
const CONSTANT: u8 = 0;
const LINEAR: u8 = 1;
const CUBIC: u8 = 2;

/// A `ValuesAndTimes` payload of keys that name their interpolation, as
/// ticks, values, interpolations and right tangents
fn keyed_curve(keys: &[(u32, f32, u8, f32)]) -> Variant {
    let count = keys.len() as u32;
    let mut data = Vec::new();
    data.extend(2u32.to_le_bytes());
    data.extend(count.to_le_bytes());
    for &(_, value, interpolation, right) in keys {
        data.extend([interpolation, if right == 0. { 0 } else { 2 }]);
        data.extend(value.to_le_bytes());

        // Roblox stores a mirror of the other tangent in one that isn't set
        data.extend(right.to_le_bytes());
        data.extend(right.to_le_bytes());
    }
    data.extend(1u32.to_le_bytes());
    data.extend(count.to_le_bytes());
    for &(tick, ..) in keys {
        data.extend(tick.to_le_bytes());
    }
    return Variant::BinaryString(data);
}

/// A CurveAnimation of one part, whose position or rotation curve has these
/// axis curves
fn curve_animation(
    part: &str,
    curve_class: &str,
    curve_properties: Vec<(&str, Variant)>,
    axes: &[(&str, Variant)],
) -> Result<Document, Box<dyn std::error::Error>> {
    let mut document = Document::new();
    let animation = add(&mut document, "CurveAnimation", "Move", None, vec![])?;
    let folder = add(&mut document, "Folder", part, Some(animation), vec![])?;
    let curve = add(
        &mut document,
        curve_class,
        "Curve",
        Some(folder),
        curve_properties,
    )?;
    for (axis, keys) in axes {
        add(
            &mut document,
            "FloatCurve",
            axis,
            Some(curve),
            vec![("ValuesAndTimes", keys.clone())],
        )?;
    }
    return Ok(document);
}

/// A KeyframeSequence whose keyframes pose only the parts listed for them,
/// each with its transform, easing style and easing direction
type SparsePose<'a> = (&'a str, Transform, u32, u32);
fn sparse_sequence(
    keyframes: &[(f32, Vec<SparsePose<'_>>)],
) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let mut document = Document::new();
    let sequence = add(&mut document, "KeyframeSequence", "Move", None, vec![])?;
    for (time, posed) in keyframes {
        let keyframe = add(
            &mut document,
            "Keyframe",
            "Keyframe",
            Some(sequence),
            vec![("Time", Variant::Float32(*time))],
        )?;
        for &(part, frame, style, direction) in posed {
            let properties = vec![
                ("CFrame", frame.into()),
                ("Weight", Variant::Float32(1.)),
                (
                    "EasingStyle",
                    Variant::Enum(rbx::EnumValue { value: style }),
                ),
                (
                    "EasingDirection",
                    Variant::Enum(rbx::EnumValue { value: direction }),
                ),
            ];
            add(&mut document, "Pose", part, Some(keyframe), properties)?;
        }
    }
    return Ok(rbx::binary::encode(&document));
}

/// A part's pose at a moment, as playback shows it on its own
fn played(data: &[u8], part: &str, time: f64) -> Result<Transform, Box<dyn std::error::Error>> {
    let mut frames = keyframes(data)?;
    for keyframe in &mut frames {
        keyframe.poses.retain(|name, _| name == part);
    }
    let playback = Playback::new(frames, None)?;
    let rest = Transform::from_position(DVec3::new(-3., 0., 0.));
    return Ok(rest.inverse() * playback.transforms(time)[0]);
}

fn turned(axis: usize, degrees: f64) -> Transform {
    let mut angles = [0.; 3];
    angles[axis] = degrees.to_radians();
    return Transform::from_euler_xyz(DVec3::ZERO, angles);
}

fn moved(x: f64) -> Transform {
    return Transform::from_position(DVec3::new(x, 0., 0.));
}

#[test]
fn retargeting_keeps_sparse_parts_moving_between_their_keys() -> TestResult {
    let still = Transform::IDENTITY;

    // The arm is keyed at the ends only, and the head at every keyframe
    for (arm, other, target, target_arm) in [
        ("Left Arm", "Head", Rig::R15, "LeftUpperArm"),
        ("LeftUpperArm", "Head", Rig::R6, "Left Arm"),
        ("LeftUpperArm", "UpperTorso", Rig::R6, "Left Arm"),
    ] {
        let raised = turned(0, 90.);
        let sparse = sparse_sequence(&[
            (0., vec![(arm, raised, 0, 0), (other, still, 0, 0)]),
            (0.5, vec![(other, still, 0, 0)]),
            (1., vec![(arm, raised, 0, 0), (other, still, 0, 0)]),
        ])?;
        let converted = convert_rig(&sparse, target)?;
        let start = played(&converted, target_arm, 0.)?;
        assert!(!start.rotation.abs_diff_eq(glam::DMat3::IDENTITY, 0.1));
        for time in [0.25, 0.5, 0.75] {
            assert_close(&played(&converted, target_arm, time)?, &start);
        }
    }
    return Ok(());
}

#[test]
fn retargeting_keeps_facial_controls() -> TestResult {
    for (part, target) in [("LeftUpperArm", Rig::R6), ("Left Arm", Rig::R15)] {
        let mut document = rbx::decode(&sequence(&[part, "Head"], &[0.], Transform::IDENTITY)?)?;
        let head = document
            .instances()
            .find(|instance| super::name(instance) == "Head")
            .ok_or("no head")?
            .referent();
        let face = add(&mut document, "Folder", "FaceControls", Some(head), vec![])?;
        add(
            &mut document,
            "NumberPose",
            "JawDrop",
            Some(face),
            vec![("Value", Variant::Float64(0.5))],
        )?;

        let converted = rbx::decode(&convert_rig(&rbx::binary::encode(&document), target)?)?;
        let jaw = converted
            .instances()
            .find(|instance| instance.class_name == "NumberPose")
            .ok_or("no facial pose")?;
        assert_eq!(super::number(jaw, "Value"), Some(0.5));
        let owner = jaw
            .parent()
            .and_then(|face| converted.get(face)?.parent())
            .and_then(|head| converted.get(head))
            .ok_or("no owner")?;
        assert_eq!(super::name(owner), "Head");
    }
    return Ok(());
}

#[test]
fn turns_past_half_a_circle_take_the_short_way() -> TestResult {
    // Each turn is 20 or 80 degrees, across a jump in the Euler angles
    for axis in 0..3 {
        for (from, to, halfway) in [(170., -170., 180.), (50., 130., 90.)] {
            let data = sparse_sequence(&[
                (0., vec![("Head", turned(axis, from), 0, 0)]),
                (1., vec![("Head", turned(axis, to), 0, 0)]),
            ])?;
            let curves = rbx::decode(&to_curves(&data, None)?)?;

            // Roblox plays each angle in a line between its two keys
            let mut angles = [0.; 3];
            for (angle, name) in angles.iter_mut().zip(["X", "Y", "Z"]) {
                let curve = curves
                    .instances()
                    .find(|instance| {
                        let parent = instance.parent().and_then(|parent| curves.get(parent));
                        return super::name(instance) == name
                            && parent
                                .is_some_and(|parent| parent.class_name == "EulerRotationCurve");
                    })
                    .ok_or("no curve")?;
                let keys = super::bytes(curve, "ValuesAndTimes").ok_or("no keys")?;
                assert_eq!(keys[4], 2);
                let value = |offset: usize| -> Result<f64, Box<dyn std::error::Error>> {
                    let bytes = keys[offset..offset + 4].try_into()?;
                    return Ok(f64::from(f32::from_le_bytes(bytes)));
                };
                *angle = f64::midpoint(value(10)?, value(24)?);
            }
            let halfway = turned(axis, halfway);
            assert_close(&Transform::from_euler_xyz(DVec3::ZERO, angles), &halfway);
        }
    }
    return Ok(());
}

#[test]
fn curves_turning_past_half_a_circle_keep_their_direction() -> TestResult {
    let tau = std::f32::consts::TAU;
    let spin = curve_animation(
        "Head",
        "EulerRotationCurve",
        vec![],
        &[(
            "Y",
            keyed_curve(&[(0, 0., LINEAR, 0.), (2400, tau, LINEAR, 0.)]),
        )],
    )?;
    let converted = to_keyframes(&rbx::binary::encode(&spin))?;
    for (time, degrees) in [(0.25, 90.), (0.5, 180.), (0.75, 270.)] {
        assert_close(&played(&converted, "Head", time)?, &turned(1, degrees));
    }
    return Ok(());
}

#[test]
fn easing_survives_curves_retargeting_and_playback() -> TestResult {
    let pose = |x: f64, style: u32, direction: u32| ("Torso", moved(x), style, direction);

    // Constant Out holds the earlier pose, In shows the later one, and InOut
    // changes halfway. Cubic plays backwards, and CubicV2 does not
    for (style, direction, early, late) in [
        (1, 1, 0., 0.),
        (1, 0, 1., 1.),
        (1, 2, 0., 1.),
        (5, 0, 0.015625, 0.421875),
        (5, 1, 0.578125, 0.984375),
        (3, 0, 0.578125, 0.984375),
        (4, 0, 0.027344, 0.527344),
        (4, 2, 0.117188, 0.617188),
        (2, 2, 0.011969, 0.988031),
        (0, 0, 0.25, 0.75),
    ] {
        let data = sparse_sequence(&[
            (0., vec![pose(0., style, direction)]),
            (1., vec![pose(1., 0, 0)]),
        ])?;
        let curves = to_curves(&data, None)?;
        for animation in [&data, &curves, &to_keyframes(&curves)?] {
            for (time, expected) in [(0.25, early), (0.75, late), (1., 1.)] {
                let x = played(animation, "Torso", time)?.position.x;
                assert!(
                    (x - expected).abs() < 0.01,
                    "style {style} direction {direction} at {time}: {x} is not {expected}"
                );
            }
        }

        let retargeted = convert_rig(&data, Rig::R15)?;
        let place = |time| -> Result<f64, Box<dyn std::error::Error>> {
            return Ok(played(&retargeted, "LowerTorso", time)?.position.x);
        };
        let (start, end) = (place(0.)?, place(1.)?);
        assert!((place(0.25)? - (start + (end - start) * early)).abs() < 0.01);
    }
    return Ok(());
}

#[test]
fn easing_spans_keyframes_that_leave_the_part_out() -> TestResult {
    let data = sparse_sequence(&[
        (
            0.,
            vec![("LeftUpperArm", moved(0.), 1, 1), ("Head", moved(0.), 0, 0)],
        ),
        (0.5, vec![("Head", moved(0.), 0, 0)]),
        (
            1.,
            vec![("LeftUpperArm", moved(1.), 0, 0), ("Head", moved(0.), 0, 0)],
        ),
    ])?;
    assert_eq!(played(&data, "LeftUpperArm", 0.75)?.position.x, 0.);

    let retargeted = convert_rig(&data, Rig::R6)?;
    let start = played(&retargeted, "Left Arm", 0.)?;
    assert_close(&played(&retargeted, "Left Arm", 0.75)?, &start);
    return Ok(());
}

#[test]
fn curve_keys_keep_their_interpolation() -> TestResult {
    let keys = |interpolation, right| {
        keyed_curve(&[(0, 0., interpolation, right), (2400, 1., LINEAR, 0.)])
    };
    for (interpolation, right, early, late) in [
        (CONSTANT, 0., 0., 0.),
        (LINEAR, 0., 0.25, 0.75),
        (CUBIC, 0., 0.15625, 0.84375),
        (CUBIC, 2., 0.4375, 0.9375),
    ] {
        let document = curve_animation(
            "Head",
            "Vector3Curve",
            vec![],
            &[("X", keys(interpolation, right))],
        )?;
        let converted = to_keyframes(&rbx::binary::encode(&document))?;
        for (time, expected) in [(0.25, early), (0.75, late), (1., 1.)] {
            let x = played(&converted, "Head", time)?.position.x;
            assert!(
                (x - expected).abs() < 0.01,
                "interpolation {interpolation} at {time}: {x} is not {expected}"
            );
        }
    }

    // An axis that steps beside one that slides still steps
    let document = curve_animation(
        "Head",
        "Vector3Curve",
        vec![],
        &[("X", keys(CONSTANT, 0.)), ("Y", keys(LINEAR, 0.))],
    )?;
    let converted = to_keyframes(&rbx::binary::encode(&document))?;
    let late = played(&converted, "Head", 0.95)?.position;
    assert!(
        late.x.abs() < 1e-6 && (late.y - 0.95).abs() < 0.01,
        "{late:?}"
    );
    return Ok(());
}

#[test]
fn euler_curves_follow_their_rotation_order() -> TestResult {
    let angles = [0.3f32, -0.7, 1.1];
    let axes = ["X", "Y", "Z"];
    let turn = |axis: usize| turned(axis, f64::from(angles[axis]).to_degrees());

    // RotationOrder's items, from 0: XYZ, XZY, YZX, YXZ, ZXY and ZYX
    let orders = [
        [0, 1, 2],
        [0, 2, 1],
        [1, 2, 0],
        [1, 0, 2],
        [2, 0, 1],
        [2, 1, 0],
    ];
    for (value, [first, second, third]) in orders.into_iter().enumerate() {
        let curves: Vec<(&str, Variant)> = axes
            .iter()
            .zip(angles)
            .map(|(&axis, angle)| (axis, keyed_curve(&[(0, angle, LINEAR, 0.)])))
            .collect();
        let order = Variant::Enum(rbx::EnumValue {
            value: value as u32,
        });
        let document = curve_animation(
            "Head",
            "EulerRotationCurve",
            vec![("RotationOrder", order)],
            &curves,
        )?;
        assert_close(
            &played(&rbx::binary::encode(&document), "Head", 0.)?,
            &(turn(first) * turn(second) * turn(third)),
        );
    }
    return Ok(());
}

#[test]
fn quaternion_rotation_curves_turn_their_part() -> TestResult {
    // Two keys a second apart, the first Linear, as Roblox Studio saves them
    let half = std::f32::consts::FRAC_1_SQRT_2;
    let mut data = Vec::new();
    data.extend(1u32.to_le_bytes());
    data.extend(2u32.to_le_bytes());
    for (kind, quaternion) in [(0x0du8, [0., 0., 0., 1.]), (0x0e, [0., half, 0., half])] {
        data.push(kind);
        data.extend(
            quaternion
                .iter()
                .flat_map(|value: &f32| value.to_le_bytes()),
        );
        data.extend([0; 8]);
    }
    data.extend(1u32.to_le_bytes());
    data.extend(2u32.to_le_bytes());
    data.extend(0u32.to_le_bytes());
    data.extend(2400u32.to_le_bytes());

    let document = curve_animation(
        "Head",
        "RotationCurve",
        vec![("ValuesAndTimes", Variant::BinaryString(data))],
        &[],
    )?;
    let converted = to_keyframes(&rbx::binary::encode(&document))?;
    for (time, degrees) in [(0., 0.), (0.5, 45.), (1., 90.)] {
        assert_close(&played(&converted, "Head", time)?, &turned(1, degrees));
    }
    return Ok(());
}

#[test]
fn times_that_are_not_numbers_do_not_stop_playback() -> TestResult {
    let animation = keyframes(&sequence(&["Left Arm"], &[0., 1.], moved(1.))?)?;
    let playback = Playback::new(animation.clone(), None)?;
    assert_eq!(playback.transforms(f64::NAN), playback.transforms(0.));

    // A keyframe without a real time has no place in the animation
    let broken = keyframes(&sequence(
        &["Left Arm"],
        &[f32::NAN, 0., f32::INFINITY],
        moved(1.),
    )?)?;
    assert_eq!(broken.len(), 1);
    let mut lost = animation;
    lost[0].time = f64::NAN;
    lost[1].time = f64::NAN;
    for time in [f64::NAN, 0., 0.5] {
        assert_eq!(Playback::new(lost.clone(), None)?.transforms(time).len(), 1);
    }
    return Ok(());
}

#[test]
fn retargeting_leaves_parts_without_weight_weightless() -> TestResult {
    let mut document = rbx::decode(&sequence(
        &["Left Arm", "Right Arm"],
        &[0., 1.],
        Transform::IDENTITY,
    )?)?;
    let arms: Vec<Referent> = document
        .instances()
        .filter(|instance| super::name(instance) == "Right Arm")
        .map(rbx::Instance::referent)
        .collect();
    for arm in arms {
        let instance = document.get_mut(arm).ok_or("no arm")?;
        instance
            .properties
            .insert("Weight".to_owned(), Variant::Float32(0.));
    }

    let converted = rbx::decode(&convert_rig(&rbx::binary::encode(&document), Rig::R15)?)?;
    let weights = |part: &str| -> Vec<Option<f64>> {
        return converted
            .instances()
            .filter(|instance| super::name(instance) == part)
            .map(|pose| super::number(pose, "Weight"))
            .collect();
    };
    assert_eq!(weights("LeftUpperArm"), [Some(1.), Some(1.)]);
    assert_eq!(weights("RightUpperArm"), [Some(0.), Some(0.)]);
    return Ok(());
}

#[test]
fn angles_stay_near_the_ones_before_them_at_a_right_angle() {
    for y in [FRAC_PI_2, -FRAC_PI_2] {
        let angles = [0.2, y, 0.5];
        let pose = Transform::from_euler_xyz(DVec3::ZERO, angles);
        let nearest = super::curves::nearest_angles(&pose, [0.2, y * 0.9, 0.5]);
        for (angle, expected) in nearest.into_iter().zip(angles) {
            assert!((angle - expected).abs() < 1e-6, "{nearest:?}");
        }
    }
}

/// How far apart two poses are turned, in degrees
fn degrees_apart(left: &Transform, right: &Transform) -> f64 {
    let [left, right] = [left, right].map(|pose| glam::DQuat::from_mat3(&pose.rotation));
    return left.angle_between(right).to_degrees();
}

/// How far a part gets apart in two animations, in degrees and in studs,
/// looking at 200 moments of their first second
fn most_apart(
    left: &[u8],
    right: &[u8],
    part: &str,
) -> Result<(f64, f64), Box<dyn std::error::Error>> {
    let player = |data: &[u8]| -> Result<Playback, Box<dyn std::error::Error>> {
        let mut frames = keyframes(data)?;
        for keyframe in &mut frames {
            keyframe.poses.retain(|name, _| name == part);
        }
        return Ok(Playback::new(frames, None)?);
    };
    let (left, right) = (player(left)?, player(right)?);
    return Ok((0..200)
        .map(|step| (f64::from(step) + 0.5) / 200.)
        .map(|time| (left.transforms(time)[0], right.transforms(time)[0]))
        .map(|(left, right)| {
            let studs = left.position.distance(right.position);
            return (degrees_apart(&left, &right), studs);
        })
        .fold((0., 0.), |(degrees, studs), (turned, moved)| {
            (degrees.max(turned), studs.max(moved))
        }));
}

/// A document whose root holds `depth` instances of a class, each in the
/// one before
fn nested(
    root_class: &str,
    class_name: &str,
    depth: usize,
) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let mut document = Document::new();
    let mut parent = add(&mut document, root_class, "Deep", None, vec![])?;
    if root_class == "KeyframeSequence" {
        parent = add(&mut document, "Keyframe", "Keyframe", Some(parent), vec![])?;
    }
    for _ in 0..depth {
        parent = add(&mut document, class_name, "Torso", Some(parent), vec![])?;
    }
    return Ok(rbx::binary::encode(&document));
}

#[test]
fn deeply_nested_animations_are_refused() -> TestResult {
    for (root_class, class_name) in [("CurveAnimation", "Folder"), ("KeyframeSequence", "Pose")] {
        let data = nested(root_class, class_name, 20_000)?;
        assert_eq!(detect_rig(&data, false), Rig::Unknown);
        assert_eq!(keyframes(&data).err(), Some(AnimationError::TooDeep));
        assert_eq!(to_keyframes(&data).err(), Some(AnimationError::TooDeep));
        assert_eq!(
            convert_rig(&data, Rig::R15).err(),
            Some(AnimationError::TooDeep)
        );
        for rig in [None, Some(Rig::R15)] {
            assert_eq!(to_curves(&data, rig).err(), Some(AnimationError::TooDeep));
        }

        // Deeper than any rig is still fine
        assert!(to_curves(&nested(root_class, class_name, 100)?, None).is_ok());
    }
    return Ok(());
}

/// A CurveAnimation of parts that each move along X by these keys
fn moving_parts(parts: usize, keys: &Variant) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let mut document = Document::new();
    let animation = add(&mut document, "CurveAnimation", "Move", None, vec![])?;
    for part in 0..parts {
        let name = format!("Part{part}");
        let folder = add(&mut document, "Folder", &name, Some(animation), vec![])?;
        let curve = add(
            &mut document,
            "Vector3Curve",
            "Position",
            Some(folder),
            vec![],
        )?;
        let properties = vec![("ValuesAndTimes", keys.clone())];
        add(&mut document, "FloatCurve", "X", Some(curve), properties)?;
    }
    return Ok(rbx::binary::encode(&document));
}

#[test]
fn baked_curves_have_a_limited_number_of_poses() -> TestResult {
    // Two smooth keys two days apart
    let keys = keyed_curve(&[(0, 0., CUBIC, 0.), (2_500_000_000, 9., CUBIC, 0.)]);
    for parts in [15, 500] {
        let mut document = rbx::decode(&moving_parts(parts, &keys)?)?;
        super::curves::to_keyframes(&mut document)?;
        let poses = super::of_class(&document, "Pose").len();
        assert!(
            (parts * 2..=super::curves::MAX_BAKED_POSES).contains(&poses),
            "{poses} poses of {parts} parts"
        );
    }
    return Ok(());
}

#[test]
fn animations_with_too_many_poses_are_refused() -> TestResult {
    // Every part is posed at each of the 600 keys, and each keyframe gets
    // a whole rig
    let keys: Vec<(u32, f32)> = (0..600).map(|tick| (tick, 0.)).collect();
    let curves = moving_parts(1000, &float_curve(&keys))?;
    assert_eq!(to_keyframes(&curves).err(), Some(AnimationError::TooLarge));

    let times: Vec<f32> = (0..40_000u16).map(f32::from).collect();
    let mut document = Document::new();
    let sequence = add(&mut document, "KeyframeSequence", "Walk", None, vec![])?;
    for time in times {
        let properties = vec![("Time", Variant::Float32(time))];
        add(
            &mut document,
            "Keyframe",
            "Keyframe",
            Some(sequence),
            properties,
        )?;
    }
    let keyframes = rbx::binary::encode(&document);
    assert_eq!(
        convert_rig(&keyframes, Rig::R15).err(),
        Some(AnimationError::TooLarge)
    );
    return Ok(());
}

#[test]
fn rigs_are_detected_from_the_parts_curves_pose() -> TestResult {
    // A folder without keys poses nothing
    let mut document = curve_animation(
        "LeftUpperArm",
        "Vector3Curve",
        vec![],
        &[(
            "X",
            keyed_curve(&[(0, 0., CUBIC, 0.), (2400, 1., CUBIC, 0.)]),
        )],
    )?;
    let animation = document.roots().next().ok_or("no animation")?.referent();
    add(&mut document, "Folder", "Handle", Some(animation), vec![])?;
    add(&mut document, "Folder", "Torso", Some(animation), vec![])?;
    let data = rbx::binary::encode(&document);
    assert_eq!(detect_rig(&data, true), Rig::R15);

    // Nor does a pose without weight, or a keyframe without a real time
    let weightless = sequence(&["Torso"], &[f32::NAN], Transform::IDENTITY)?;
    assert_eq!(detect_rig(&weightless, false), Rig::Unknown);
    let leg = sequence(&["RightUpperLeg"], &[0.], Transform::IDENTITY)?;
    assert_eq!(detect_rig(&leg, true), Rig::R15);
    return Ok(());
}

/// An R15 animation of an arm that turns in one eased movement, and of a
/// torso that turns by `degrees` in two, with a keyframe between them at
/// `middle`
fn arm_and_torso(
    (style, direction): (u32, u32),
    degrees: f64,
    middle: f32,
) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let torso = |turn: f64| ("UpperTorso", turned(2, turn), 0, 0);
    return sparse_sequence(&[
        (
            0.,
            vec![("LeftUpperArm", turned(0, 0.), style, direction), torso(0.)],
        ),
        (middle, vec![torso(degrees)]),
        (1., vec![("LeftUpperArm", turned(0, 86.), 0, 0), torso(0.)]),
    ]);
}

/// The animation again, keyed every 480th of a second
fn densely_keyed(data: &[u8], parts: &[&str]) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let playback = Playback::new(keyframes(data)?, None)?;
    let rest = playback.parts().iter().enumerate().map(|(index, part)| {
        let place = Transform::from_position(DVec3::new(index as f64 * 1.5 - 3., 0., 0.));
        return (part.name.clone(), place.inverse());
    });
    let rest: Vec<(String, Transform)> = rest.collect();
    let frames: Vec<(f32, Vec<SparsePose<'_>>)> = (0..=480u16)
        .map(|step| {
            let time = f32::from(step) / 480.;
            let poses = playback.transforms(f64::from(time));
            let posed = rest
                .iter()
                .zip(poses)
                .filter_map(|((name, rest), pose)| {
                    let part = parts.iter().find(|part| *part == name)?;
                    return Some((*part, *rest * pose, 0, 0));
                })
                .collect();
            return (time, posed);
        })
        .collect();
    return sparse_sequence(&frames);
}

#[test]
fn easing_survives_a_torso_key_inside_a_limbs_movement() -> TestResult {
    let parts = ["LeftUpperArm", "UpperTorso"];
    for easing in [
        (5, 0),
        (5, 1),
        (3, 0),
        (4, 1),
        (2, 1),
        (1, 0),
        (1, 1),
        (1, 2),
    ] {
        for (degrees, middle) in [(0., 0.1), (0., 0.9), (40., 0.5)] {
            let data = arm_and_torso(easing, degrees, middle)?;
            let converted = convert_rig(&data, Rig::R6)?;
            let expected = convert_rig(&densely_keyed(&data, &parts)?, Rig::R6)?;
            let (turned, moved) = most_apart(&converted, &expected, "Left Arm")?;

            // Lines cut the corners of a bounce and the peaks of a swing. In
            // one piece, the arm goes in a line where the R15 one swings
            // around its shoulder
            let most_turned = if easing.0 == 2 || easing.0 == 4 {
                3.5
            } else {
                0.5
            };
            let most_moved = if degrees == 0. { 0.3 } else { 0.05 };
            assert!(
                turned < most_turned && moved < most_moved,
                "easing {easing:?}, torso {degrees} at {middle}: {turned} degrees, {moved} studs"
            );

            // A torso that stays still leaves the movement in one piece
            if degrees == 0. {
                assert_eq!(keyframes(&converted)?.len(), 3);
            }
        }
    }
    return Ok(());
}

#[test]
fn keyframes_added_for_easing_are_in_order_of_time() -> TestResult {
    let converted = rbx::decode(&convert_rig(&arm_and_torso((5, 0), 40., 0.5)?, Rig::R6)?)?;
    let sequence = converted.roots().next().ok_or("no sequence")?;
    let times: Vec<f64> = super::children(&converted, sequence)
        .filter_map(|keyframe| super::number(keyframe, "Time"))
        .collect();
    assert!(times.len() > 3);
    assert!(times.is_sorted(), "{times:?}");
    return Ok(());
}

#[test]
fn retargeting_gives_no_weight_to_parts_that_are_never_posed() -> TestResult {
    let r15_arm = ["RightUpperArm", "RightLowerArm", "RightHand"];
    let r15_torso = ["LowerTorso", "UpperTorso"];
    for (posed, target, expected) in [
        (&["Right Arm"][..], Rig::R15, &r15_arm[..]),
        (&["Torso"], Rig::R15, &r15_torso),
        (&["RightUpperArm"], Rig::R6, &["Right Arm"]),
        (&["RightHand"], Rig::R6, &[]),
        // Limbs hang from the torso, but it does not pose them
        (
            &["UpperTorso", "RightLowerArm"],
            Rig::R6,
            &["Right Arm", "Torso"],
        ),
    ] {
        let frames: Vec<(f32, Vec<SparsePose<'_>>)> = [0., 1.]
            .map(|time| {
                (
                    time,
                    posed
                        .iter()
                        .map(|&part| (part, turned(0, 30.), 0, 0))
                        .collect(),
                )
            })
            .into();
        let converted = rbx::decode(&convert_rig(&sparse_sequence(&frames)?, target)?)?;
        let weighted: std::collections::BTreeSet<&str> = converted
            .instances()
            .filter(|pose| pose.class_name == "Pose")
            .filter(|pose| super::number(pose, "Weight") != Some(0.))
            .map(super::name)
            .collect();
        assert_eq!(weighted, expected.iter().copied().collect(), "{posed:?}");

        // Curves have no weight, so any at all would hold a part still
        let curves = rbx::decode(&to_curves(
            &convert_rig(&sparse_sequence(&frames)?, target)?,
            None,
        )?)?;
        let curved: std::collections::BTreeSet<&str> = curves
            .instances()
            .filter(|folder| folder.class_name == "Folder")
            .filter(|folder| {
                super::children(&curves, folder).any(|child| child.class_name == "Vector3Curve")
            })
            .map(super::name)
            .collect();
        assert_eq!(curved, expected.iter().copied().collect(), "{posed:?}");
    }
    return Ok(());
}

#[test]
fn curves_last_as_long_as_the_keyframes() -> TestResult {
    let data = sparse_sequence(&[
        (
            0.,
            vec![("Torso", moved(0.), 0, 0), ("Head", moved(0.), 0, 0)],
        ),
        (0.5, vec![("Head", moved(1.), 0, 0)]),
        (2., vec![]),
    ])?;
    let curves = to_curves(&data, None)?;
    assert_eq!(Playback::read(&curves)?.duration(), 2.);
    assert_eq!(played(&curves, "Head", 1.5)?.position.x, 1.);
    return Ok(());
}

/// Four keyframes, `seconds` apart, that turn a part up to 34 degrees about
/// each axis
fn tumbling(seconds: f32) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let angles = [
        [30., -34., 12.],
        [-28., 31., -33.],
        [34., 25., 30.],
        [-20., -30., -34.],
    ];
    let frames: Vec<(f32, Vec<SparsePose<'_>>)> = angles
        .into_iter()
        .zip([0., 1., 2., 3.])
        .map(|(angles, place)| {
            let pose = Transform::from_euler_xyz(DVec3::ZERO, angles.map(f64::to_radians));
            return (place * seconds, vec![("Head", pose, 0, 0)]);
        })
        .collect();
    return sparse_sequence(&frames);
}

#[test]
fn curves_follow_the_arc_between_two_poses() -> TestResult {
    let data = tumbling(0.25)?;
    let curves = to_curves(&data, None)?;
    let (apart, _) = most_apart(&data, &to_keyframes(&curves)?, "Head")?;
    assert!(apart < 1.1, "{apart} degrees apart");

    // Turns about one axis need no more keys
    let plain = sparse_sequence(&[
        (0., vec![("Head", turned(1, 0.), 0, 0)]),
        (1., vec![("Head", turned(1, 80.), 0, 0)]),
    ])?;
    assert_eq!(keyframes(&to_curves(&plain, None)?)?.len(), 2);
    return Ok(());
}

/// Curves as Roblox Studio saved them, with keys and markers at 0.2, 1 and
/// 2.5 seconds
const STUDIO_FLOATS: &str = "02000000040000000000 0000803f 00000000 00000000 0100 00000040 0000a03f 0000a03f \
     0203 00004040 0000003f 0000803e 0100 00008040 00000000 00000000 \
     01000000 04000000 00000000 e0010000 60090000 70170000";
const STUDIO_MARKERS: &str =
    "02000000 03000000 61626300 646500 00 01000000 03000000 e0010000 60090000 70170000";

fn hex(text: &str) -> Vec<u8> {
    let digits: Vec<u32> = text.chars().filter_map(|char| char.to_digit(16)).collect();
    return digits
        .as_chunks::<2>()
        .0
        .iter()
        .map(|[high, low]| (high * 16 + low) as u8)
        .collect();
}

#[test]
fn curves_saved_by_studio_play_at_their_own_times() -> TestResult {
    let mut document = curve_animation(
        "Head",
        "Vector3Curve",
        vec![],
        &[("X", Variant::BinaryString(hex(STUDIO_FLOATS)))],
    )?;
    let animation = document.roots().next().ok_or("no animation")?.referent();
    let properties = vec![("ValuesAndTimes", Variant::BinaryString(hex(STUDIO_MARKERS)))];
    add(
        &mut document,
        "MarkerCurve",
        "Step",
        Some(animation),
        properties,
    )?;

    // The values are what Studio itself gives for these times
    let data = rbx::binary::encode(&document);
    for (time, expected) in [(0.1, 1.), (0.6, 2.5), (1.5, 3.314815), (1.75, 3.546875)] {
        let x = played(&data, "Head", time)?.position.x;
        assert!(
            (x - expected).abs() < 0.01,
            "at {time}: {x} is not {expected}"
        );
    }

    let converted = rbx::decode(&to_keyframes(&data)?)?;
    let mut markers = Vec::new();
    for marker in converted
        .instances()
        .filter(|instance| instance.class_name == "KeyframeMarker")
    {
        let keyframe = marker.parent().and_then(|parent| converted.get(parent));
        let time = keyframe.and_then(|keyframe| super::number(keyframe, "Time"));
        let Some(Variant::String(value)) = marker.properties.get("Value") else {
            return Err("a marker without a value".into());
        };
        markers.push((time.ok_or("a marker without a time")?, value.as_str()));
    }
    markers.sort_by(|a, b| a.0.total_cmp(&b.0));
    let expected = [(0.2, "abc"), (1., "de"), (2.5, "")];
    assert_eq!(markers.len(), expected.len());
    for ((time, value), (expected_time, expected_value)) in markers.into_iter().zip(expected) {
        assert!((time - expected_time).abs() < 1e-4);
        assert_eq!(value, expected_value);
    }

    // They are written the way Studio writes them
    let curves = rbx::decode(&to_curves(&to_keyframes(&data)?, None)?)?;
    let written = curves
        .instances()
        .find(|instance| instance.class_name == "MarkerCurve");
    let written = written.and_then(|curve| curve.properties.get("ValuesAndTimes"));
    assert_eq!(written, Some(&Variant::BinaryString(hex(STUDIO_MARKERS))));
    return Ok(());
}
