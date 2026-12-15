//! Rust checks of the document area. How it reads Fleasion's real documents
//! is checked from Python, in `tests/test_libfleasion_rbx.py`

use super::variant::{
    Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint, Content,
    CustomPhysicalProperties, EnumValue, Faces, Font, NumberRange, NumberSequence,
    NumberSequenceKeypoint, PhysicalProperties, Ray, Rect, SecurityCapabilities, UDim, UDim2,
    UniqueId, Vector2, Vector2int16, Vector3, Vector3int16,
};
use super::{
    Document, Format, Name, Properties, RawChunk, Variant, binary, convert, decode, strip_prefix,
    xml,
};
use crate::asset::AssetKind;

/// A value of every format
fn every_variant(target: i32) -> Vec<Variant> {
    let cframe = CFrame {
        position: Vector3 {
            x: 1.5,
            y: -2.0,
            z: 1e-7,
        },
        orientation: [[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
    };
    vec![
        Variant::String("Brick <&> \"quoted\"".to_owned()),
        Variant::BinaryString(vec![0, 159, 146, 150, 255]),
        Variant::Bool(true),
        Variant::Int32(-123_456),
        Variant::Float32(0.1),
        Variant::Float64(-1.0e300),
        Variant::UDim(UDim {
            scale: 0.5,
            offset: -10,
        }),
        Variant::UDim2(UDim2 {
            x: UDim {
                scale: 1.0,
                offset: 2,
            },
            y: UDim {
                scale: 0.25,
                offset: -3,
            },
        }),
        Variant::Ray(Ray {
            origin: Vector3 {
                x: 1.0,
                y: 2.0,
                z: 3.0,
            },
            direction: Vector3 {
                x: 0.0,
                y: -1.0,
                z: 0.0,
            },
        }),
        Variant::Faces(Faces { bits: 0b101101 }),
        Variant::Axes(Axes { bits: 0b101 }),
        Variant::BrickColor(BrickColor { number: 194 }),
        Variant::Color3(Color3 {
            r: 0.2,
            g: 0.4,
            b: 1.0,
        }),
        Variant::Vector2(Vector2 { x: 3.0, y: -4.5 }),
        Variant::Vector3(Vector3 {
            x: f32::MAX,
            y: f32::MIN_POSITIVE,
            z: 0.0,
        }),
        Variant::Vector2int16(Vector2int16 { x: -5, y: 7 }),
        Variant::CFrame(cframe),
        Variant::Enum(EnumValue { value: 3 }),
        Variant::Ref(Some(target)),
        Variant::Vector3int16(Vector3int16 { x: 1, y: -2, z: 3 }),
        Variant::NumberSequence(NumberSequence {
            keypoints: vec![
                NumberSequenceKeypoint {
                    time: 0.0,
                    value: 1.0,
                    envelope: 0.0,
                },
                NumberSequenceKeypoint {
                    time: 1.0,
                    value: 0.5,
                    envelope: 0.25,
                },
            ],
        }),
        Variant::ColorSequence(ColorSequence {
            keypoints: vec![ColorSequenceKeypoint {
                time: 0.0,
                color: Color3 {
                    r: 1.0,
                    g: 0.0,
                    b: 0.5,
                },
            }],
        }),
        Variant::NumberRange(NumberRange {
            min: -1.0,
            max: 2.0,
        }),
        Variant::Rect(Rect {
            min: Vector2 { x: 0.0, y: 1.0 },
            max: Vector2 { x: 2.0, y: 3.0 },
        }),
        Variant::PhysicalProperties(PhysicalProperties::Custom(CustomPhysicalProperties {
            density: 0.7,
            friction: 0.3,
            elasticity: 0.5,
            friction_weight: 1.0,
            elasticity_weight: 1.0,
            acoustic_absorption: Some(0.8),
        })),
        Variant::Color3uint8(Color3uint8 {
            r: 10,
            g: 200,
            b: 30,
        }),
        Variant::Int64(-9_000_000_000),
        Variant::SharedString(b"shared payload".to_vec()),
        Variant::Bytecode(vec![1, 2, 3]),
        Variant::OptionalCFrame(Some(cframe)),
        Variant::UniqueId(UniqueId {
            index: 7,
            time: 1_700_000_000,
            random: 0x8123_4567_89ab_cdef,
        }),
        Variant::Font(Font {
            family: "rbxasset://fonts/families/SourceSansPro.json".to_owned(),
            weight: 700,
            style: 1,
            cached_face_id: "rbxasset://fonts/SourceSansPro-Bold.ttf".to_owned(),
        }),
        Variant::SecurityCapabilities(SecurityCapabilities { bits: u64::MAX - 1 }),
        Variant::Content(Content::Uri("rbxassetid://123".to_owned())),
    ]
}

/// A model with a property of every format on a child, referencing the root
fn sample() -> Document {
    let mut document = Document::new();
    let root = document.insert("Model", None).expect("root");
    let part = document.insert("Part", Some(root)).expect("part");
    document.insert("Folder", Some(root)).expect("folder");
    document.set_metadata("ExplicitAutoJoints", "true");
    let instance = document.get_mut(part).expect("part exists");
    for (index, value) in every_variant(root).into_iter().enumerate() {
        instance
            .properties
            .insert(format!("{index:02}{}", value.format()), value);
    }
    return document;
}

/// Each instance's class, properties and child count, breadth first
type Shape = Vec<(String, Vec<(String, Variant)>, usize)>;

/// The tree and properties of a document, independent of referents
fn shape(document: &Document) -> Shape {
    let mut order: Vec<i32> = document.roots().map(|root| root.referent()).collect();
    let mut index = 0;
    while index < order.len() {
        order.extend_from_slice(document.get(order[index]).expect("instance").children());
        index += 1;
    }
    let position = |referent: i32| {
        order
            .iter()
            .position(|&candidate| candidate == referent)
            .map(|p| p as i32)
    };
    return order
        .iter()
        .map(|&referent| {
            let instance = document.get(referent).expect("instance");
            let properties = instance
                .properties
                .iter()
                .map(|(name, value)| {
                    let value = match value {
                        Variant::Ref(target) => Variant::Ref(target.and_then(position)),
                        other => other.clone(),
                    };
                    (name.to_string(), value)
                })
                .collect();
            (
                instance.class_name.to_string(),
                properties,
                instance.children().len(),
            )
        })
        .collect();
}

#[test]
fn binary_round_trips_every_format() {
    let document = sample();
    let decoded = binary::decode(&binary::encode(&document)).expect("decode");
    assert_eq!(shape(&decoded), shape(&document));
    assert_eq!(decoded.metadata, document.metadata);
}

#[test]
fn xml_round_trips_every_format() {
    let document = sample();
    let text = xml::encode(&document);
    let decoded = xml::decode(&text).expect("decode");
    let mut expected = shape(&document);
    // XML stores bytecode as a binary string
    for (_, properties, _) in &mut expected {
        for (_, value) in properties.iter_mut() {
            if let Variant::Bytecode(bytes) = value {
                *value = Variant::BinaryString(bytes.clone());
            }
        }
    }
    assert_eq!(shape(&decoded), expected);
}

#[test]
fn instances_of_a_class_share_its_properties() {
    // The binary format stores each property for every instance of a class
    let mut document = Document::new();
    let first = document.insert("Part", None).expect("first");
    document.insert("Part", None).expect("second");
    let instance = document.get_mut(first).expect("first exists");
    instance
        .properties
        .insert("Anchored".to_owned(), Variant::Bool(true));
    let decoded = binary::decode(&binary::encode(&document)).expect("decode");
    let values: Vec<_> = decoded
        .instances()
        .map(|instance| instance.properties.get("Anchored").cloned())
        .collect();
    assert_eq!(
        values,
        [Some(Variant::Bool(true)), Some(Variant::Bool(false))]
    );
}

#[test]
fn unknown_chunks_survive() {
    let mut document = sample();
    document.raw_chunks.push(RawChunk {
        name: *b"SIGN",
        data: vec![1, 2, 3],
    });
    let decoded = binary::decode(&binary::encode(&document)).expect("decode");
    assert_eq!(decoded.raw_chunks, document.raw_chunks);
}

#[test]
fn places_hold_services_or_place_classes() {
    let model = sample();
    assert!(!model.is_place());

    let mut by_class = Document::new();
    by_class.insert("Workspace", None).expect("workspace");
    assert!(by_class.is_place());

    // Binary places mark their services, whatever their class
    let mut by_service = Document::new();
    let service = by_service.insert("AssetService", None).expect("service");
    assert!(!by_service.is_place());
    by_service.get_mut(service).expect("service").is_service = true;
    assert!(by_service.is_place());
    assert!(
        binary::decode(&binary::encode(&by_service))
            .expect("decode")
            .is_place()
    );
    assert!(decode(b"plain").is_err());
}

#[test]
fn conversion_changes_only_the_encoding() {
    let model = binary::encode(&sample());
    let xml_model = convert(&model, AssetKind::Rbxmx).expect("to XML");
    assert!(xml_model.starts_with(b"<?xml"));
    assert_eq!(convert(&model, AssetKind::Rbxm).expect("as it is"), model);
    let back = decode(&convert(&xml_model, AssetKind::Rbxm).expect("back")).expect("decode");
    assert_eq!(back.len(), sample().len());

    // A kind can't turn a model into a place, nor name a format that is no document
    assert!(matches!(
        convert(&model, AssetKind::Rbxl),
        Err(super::RbxError::Invalid(_))
    ));
    assert!(matches!(
        convert(&model, AssetKind::Png),
        Err(super::RbxError::Invalid(_))
    ));
    assert!(convert(b"plain", AssetKind::Rbxm).is_err());
    let empty = xml::encode(&Document::new());
    assert_eq!(
        convert(&empty, AssetKind::Rbxmx).expect("empty model"),
        empty
    );
    assert!(convert(b"<html/>", AssetKind::Rbxmx).is_err());

    let mut place = Document::new();
    place.insert("Workspace", None).expect("workspace");
    let place = xml::encode(&place);
    assert!(
        convert(&place, AssetKind::Rbxl)
            .expect("to binary")
            .starts_with(binary::MAGIC)
    );
    assert!(convert(&place, AssetKind::Rbxm).is_err());
}

#[test]
fn xml_refuses_entities() {
    let doc = b"<!DOCTYPE x [<!ENTITY e \"boom\">]><roblox>&e;</roblox>";
    assert!(xml::decode(doc).is_err());
}

#[test]
fn tree_editing() {
    let mut document = Document::new();
    let a = document.insert("Folder", None).expect("a");
    let b = document.insert("Folder", Some(a)).expect("b");
    assert!(document.set_parent(a, Some(b)).is_err());
    document.set_parent(b, None).expect("detach");
    assert_eq!(document.roots().count(), 2);
    assert_eq!(document.remove(a), 1);
    assert_eq!(document.len(), 1);
    assert_eq!("Vector3".parse(), Ok(Format::Vector3));
}

#[test]
fn truncated_binary_is_an_error() {
    let file = binary::encode(&sample());
    for cut in [10, 40, file.len() / 2, file.len() - 5] {
        assert!(binary::decode(&file[..cut]).is_err() || cut > file.len() - 20);
    }
}

#[test]
fn prefixes_before_a_document_are_dropped() {
    assert_eq!(
        strip_prefix(b"metadata\n\n<roblox><Item /></roblox>"),
        b"<roblox><Item /></roblox>"
    );
    assert_eq!(
        strip_prefix(b"junk<roblox!\x89\xff"),
        b"junk<roblox!\x89\xff"
    );
    assert_eq!(strip_prefix(b"<roblox></roblox>"), b"<roblox></roblox>");
    assert_eq!(strip_prefix(b"not a document"), b"not a document");

    // Markup at the start is the document's own, such as its declaration
    let declared = b"<?xml version=\"1.0\"?><roblox></roblox>";
    assert_eq!(strip_prefix(declared), declared);
    let wrapped = [b"metadata\n".as_slice(), declared].concat();
    assert_eq!(strip_prefix(&wrapped), declared);
}

#[test]
fn values_are_written_and_read_back_as_text() {
    let vector = Variant::Vector3(Vector3 {
        x: 1.5,
        y: 0.1,
        z: -3.0,
    });
    assert_eq!(vector.to_text(), "1.5, 0.1, -3");
    assert_eq!(Variant::Float64(1e-9).to_text(), "0");
    assert_eq!(Variant::Float64(1234567.5).to_text(), "1.23457e6");
    assert_eq!(Variant::Float64(0.000123456).to_text(), "0.000123456");
    assert_eq!(Variant::BinaryString(b"text".to_vec()).to_text(), "text");
    assert_eq!(Variant::BinaryString(vec![0, 159]).to_text(), "AJ8=");

    // Numbers are found anywhere, and missing ones are zero
    assert_eq!(
        vector.edited("x = 2, y = .5"),
        Variant::Vector3(Vector3 {
            x: 2.0,
            y: 0.5,
            z: 0.0
        })
    );
    assert_eq!(Variant::Int32(0).edited("0x10"), Variant::Int32(16));
    assert_eq!(Variant::Int32(0).edited("1e12"), Variant::Int32(i32::MAX));
    assert_eq!(
        Variant::Faces(Faces::default()).edited("top | front"),
        Variant::Faces(Faces { bits: 0b10_0010 })
    );

    // Three numbers move a frame and keep its rotation
    let turned = CFrame {
        position: Vector3::default(),
        orientation: [[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
    };
    let Variant::CFrame(moved) = Variant::CFrame(turned).edited("1 2 3") else {
        panic!("a CFrame edits to a CFrame");
    };
    assert_eq!(moved.orientation, turned.orientation);
    assert_eq!(
        moved.position,
        Vector3 {
            x: 1.0,
            y: 2.0,
            z: 3.0
        }
    );

    // An instance Content stays one while its text is a referent
    let object = Variant::Content(Content::Object(Some(3)));
    assert_eq!(
        object.edited("external 7"),
        Variant::Content(Content::ExternalObject(Some(7)))
    );
    assert_eq!(
        object.edited("rbxassetid://1"),
        Variant::Content(Content::Uri("rbxassetid://1".to_owned()))
    );
    assert_eq!(object.edited(" "), Variant::Content(Content::None));

    // Values convert through their text, and bytes through UTF-8
    assert_eq!(
        vector.convert(Format::Color3),
        Variant::Color3(Color3 {
            r: 1.5,
            g: 0.1,
            b: -3.0
        })
    );
    assert_eq!(
        Variant::BinaryString(b"hi".to_vec()).convert(Format::String),
        Variant::String("hi".to_owned())
    );
}

#[test]
fn removed_referents_are_not_handed_out_again() {
    let mut document = Document::new();
    let model = document.insert("Model", None).expect("model");
    let part = document.insert("Part", Some(model)).expect("part");
    document.remove(part);
    let folder = document.insert("Folder", Some(model)).expect("folder");
    assert_ne!(folder, part);
    assert!(document.get(part).is_none());
}

#[test]
fn edited_text_is_read_without_overflow_or_stray_signs() {
    let int64 = Variant::Int64(0);
    assert_eq!(
        int64.edited("--170141183460469231731687303715884105728"),
        Variant::Int64(i64::MIN)
    );
    assert_eq!(int64.edited("1_000"), Variant::Int64(1000));
    assert_eq!(int64.edited("1__2"), Variant::Int64(1));
    assert_eq!(int64.edited("0x-10"), Variant::Int64(0));
    assert_eq!(Variant::Float64(1e15 + 1.0).to_text(), "1000000000000001");

    // A lone sign is no referent, so the text is a URI
    let object = Variant::Content(Content::Object(Some(1)));
    assert_eq!(
        object.edited("-"),
        Variant::Content(Content::Uri("-".to_owned()))
    );
}

#[test]
fn names_compare_and_look_up_as_their_text() {
    let name = Name::from("CFrame");
    assert_eq!(name, "CFrame");
    assert_eq!("CFrame", name);
    assert_eq!(name, "CFrame".to_owned());
    assert_eq!(format!("{name} {name:?}"), "CFrame \"CFrame\"");
    let anchored = Name::from("Anchored");
    assert!(anchored < name, "names order as their text");

    let copy = name.clone();
    assert!(
        std::ptr::eq(copy.as_str(), name.as_str()),
        "copies share the text"
    );
}

#[test]
fn properties_keep_name_order_and_the_last_of_a_repeated_name() {
    let mut properties = Properties::new();
    assert_eq!(properties.insert("Size", Variant::Int32(1)), None);
    assert_eq!(properties.insert("Anchored", Variant::Bool(true)), None);
    assert_eq!(
        properties.insert("Name", Variant::String("A".to_owned())),
        None
    );
    assert_eq!(
        properties.insert("Size", Variant::Int32(2)),
        Some(Variant::Int32(1))
    );
    let names: Vec<&str> = properties.keys().map(Name::as_str).collect();
    assert_eq!(names, ["Anchored", "Name", "Size"]);
    assert_eq!(properties["Size"], Variant::Int32(2));
    assert!(properties.contains_key("Name") && !properties.contains_key("Missing"));
    assert_eq!(
        properties.remove("Name"),
        Some(Variant::String("A".to_owned()))
    );
    assert_eq!(properties.len(), 2);

    let collected: Properties = [
        ("B", Variant::Int32(1)),
        ("A", Variant::Int32(2)),
        ("B", Variant::Int32(3)),
    ]
    .into_iter()
    .collect();
    let entries: Vec<(&str, &Variant)> = collected
        .iter()
        .map(|(name, value)| (name.as_str(), value))
        .collect();
    assert_eq!(
        entries,
        [("A", &Variant::Int32(2)), ("B", &Variant::Int32(3))]
    );
}

/// Two parts with the same properties, as a reader shares their names
fn twin_parts() -> Document {
    let mut document = Document::new();
    for _ in 0..2 {
        let part = document.insert("Part", None).expect("part");
        let instance = document.get_mut(part).expect("part exists");
        instance
            .properties
            .insert("Name", Variant::String("Brick".to_owned()));
        instance.properties.insert("Anchored", Variant::Bool(true));
    }
    return document;
}

#[test]
fn readers_share_class_and_property_names_between_instances() {
    for (format, read) in [
        ("binary", binary::decode(&binary::encode(&twin_parts()))),
        ("xml", xml::decode(&xml::encode(&twin_parts()))),
    ] {
        let read = read.expect("decode");
        let [first, second]: [_; 2] = read
            .instances()
            .collect::<Vec<_>>()
            .try_into()
            .expect("two parts");
        assert!(
            std::ptr::eq(first.class_name.as_str(), second.class_name.as_str()),
            "{format} class names are shared"
        );
        for (a, b) in first.properties.keys().zip(second.properties.keys()) {
            assert!(
                std::ptr::eq(a.as_str(), b.as_str()),
                "{format} property {a} is shared"
            );
        }
        assert_eq!(first.properties, second.properties);
    }
}

#[test]
fn binary_keeps_the_last_of_two_property_chunks_with_one_name() {
    let mut document = Document::new();
    let part = document.insert("Part", None).expect("part");
    document
        .get_mut(part)
        .expect("part exists")
        .properties
        .insert("Name", Variant::String("First".to_owned()));
    let mut file = binary::encode(&document);

    // A second Name chunk, before END, set to "Second"
    let end = file
        .windows(4)
        .rposition(|window| window == b"END\0")
        .expect("END chunk");
    let mut prop = Vec::new();
    prop.extend_from_slice(&0_u32.to_le_bytes());
    prop.extend_from_slice(&4_u32.to_le_bytes());
    prop.extend_from_slice(b"Name");
    prop.push(Format::String.binary_id());
    prop.extend_from_slice(&6_u32.to_le_bytes());
    prop.extend_from_slice(b"Second");
    let mut chunk = Vec::new();
    chunk.extend_from_slice(b"PROP");
    chunk.extend_from_slice(&0_u32.to_le_bytes());
    chunk.extend_from_slice(&(prop.len() as u32).to_le_bytes());
    chunk.extend_from_slice(&0_u32.to_le_bytes());
    chunk.extend_from_slice(&prop);
    file.splice(end..end, chunk);

    let read = binary::decode(&file).expect("decode");
    let instance = read.instances().next().expect("part");
    assert_eq!(
        instance.properties.get("Name"),
        Some(&Variant::String("Second".to_owned()))
    );
}
