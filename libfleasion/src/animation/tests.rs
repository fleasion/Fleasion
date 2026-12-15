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
    let x_keys = float_curve(&[(0, 0.), (14400, 2.)]);
    add(
        &mut document,
        "FloatCurve",
        "X",
        Some(position),
        vec![("ValuesAndTimes", x_keys)],
    )?;
    let y_keys = float_curve(&[(7200, 5.)]);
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
    let mut markers = 1u32.to_le_bytes().to_vec();
    markers.extend(0.25f32.to_le_bytes());
    markers.extend(4u32.to_le_bytes());
    markers.extend(b"step");
    add(
        &mut document,
        "MarkerCurve",
        "Footstep",
        Some(animation),
        vec![("Markers", Variant::BinaryString(markers))],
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
