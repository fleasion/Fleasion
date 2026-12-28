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
use crate::compression::lz4;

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
        Variant::SharedString(b"shared payload".as_slice().into()),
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

/// How deep a file can nest instances while staying small
const DEEP: usize = 50_000;

/// A binary file of one chunk after another, each stored uncompressed
fn chunks(entries: &[(&[u8; 4], Vec<u8>)]) -> Vec<u8> {
    let mut file = [binary::MAGIC.as_slice(), &[0; 18]].concat();
    for (name, data) in entries {
        file.extend_from_slice(*name);
        file.extend_from_slice(&0_u32.to_le_bytes());
        file.extend_from_slice(&(data.len() as u32).to_le_bytes());
        file.extend_from_slice(&0_u32.to_le_bytes());
        file.extend_from_slice(data);
    }
    return file;
}

/// Referents as a binary file stores them: zigzag deltas, byte-interleaved
fn stored_referents(referents: &[i32]) -> Vec<u8> {
    let mut previous = 0;
    let deltas: Vec<[u8; 4]> = referents
        .iter()
        .map(|&referent| {
            let delta = referent - previous;
            previous = referent;
            (((delta << 1) ^ (delta >> 31)) as u32).to_be_bytes()
        })
        .collect();
    return (0..4)
        .flat_map(|plane| deltas.iter().map(move |bytes| bytes[plane]))
        .collect();
}

/// An INST chunk's data
fn inst_chunk(type_index: u32, class_name: &str, referents: &[i32]) -> Vec<u8> {
    let mut data = type_index.to_le_bytes().to_vec();
    data.extend_from_slice(&(class_name.len() as u32).to_le_bytes());
    data.extend_from_slice(class_name.as_bytes());
    data.push(0);
    data.extend_from_slice(&(referents.len() as u32).to_le_bytes());
    data.extend(stored_referents(referents));
    return data;
}

/// A binary file of one chunk after another, each LZ4-compressed
fn packed_chunks(entries: &[(&[u8; 4], Vec<u8>)]) -> Vec<u8> {
    let mut file = chunks(&[]);
    for (name, data) in entries {
        let packed = lz4::compress_block(data);
        file.extend_from_slice(*name);
        file.extend_from_slice(&(packed.len() as u32).to_le_bytes());
        file.extend_from_slice(&(data.len() as u32).to_le_bytes());
        file.extend_from_slice(&0_u32.to_le_bytes());
        file.extend(packed);
    }
    return file;
}

/// A PROP chunk's data
fn prop_chunk(type_index: u32, name: &str, type_id: u8, payload: &[u8]) -> Vec<u8> {
    let mut data = type_index.to_le_bytes().to_vec();
    data.extend_from_slice(&(name.len() as u32).to_le_bytes());
    data.extend_from_slice(name.as_bytes());
    data.push(type_id);
    data.extend_from_slice(payload);
    return data;
}

/// A PRNT chunk's data, from pairs of a child and its parent
fn prnt_chunk(links: &[(i32, i32)]) -> Vec<u8> {
    let (children, parents): (Vec<i32>, Vec<i32>) = links.iter().copied().unzip();
    let mut data = vec![0];
    data.extend_from_slice(&(links.len() as u32).to_le_bytes());
    data.extend(stored_referents(&children));
    data.extend(stored_referents(&parents));
    return data;
}

#[test]
fn deep_documents_do_not_exhaust_the_stack() {
    let text = [
        "<roblox>",
        &"<Item class=\"Folder\">".repeat(DEEP),
        &"</Item>".repeat(DEEP),
        "</roblox>",
    ]
    .concat();
    let read = xml::decode(text.as_bytes()).expect("decode");
    assert_eq!(read.len(), DEEP);
    assert_eq!(binary::decode(&binary::encode(&read)), Ok(read.clone()));

    // Indentation as deep as the tree would make the file grow with its square
    let written = xml::encode(&read);
    assert!(written.len() < DEEP * 1000);
    assert_eq!(xml::decode(&written), Ok(read));

    let elements = [
        "<roblox>",
        &"<a>".repeat(DEEP),
        &"</a>".repeat(DEEP),
        "</roblox>",
    ]
    .concat();
    assert!(xml::decode(elements.as_bytes()).is_ok());
}

/// A file of three parts named after their referents, with a property of an
/// unknown type holding one byte for each
fn parts_with_unknown_property(links: &[(i32, i32)]) -> Vec<u8> {
    let names: Vec<u8> = [b"2", b"0", b"1"]
        .iter()
        .flat_map(|name| [1_u32.to_le_bytes().as_slice(), name.as_slice()].concat())
        .collect();
    return chunks(&[
        (b"INST", inst_chunk(0, "Part", &[2, 0, 1])),
        (b"PROP", prop_chunk(0, "Name", 0x01, &names)),
        (b"PROP", prop_chunk(0, "Future", 0x7f, b"201")),
        (b"PRNT", prnt_chunk(links)),
        (b"END\0", b"</roblox>".to_vec()),
    ]);
}

/// The unknown property's bytes next to the names of the instances they belong to
fn unknown_values(document: &Document) -> Option<(String, Vec<u8>)> {
    let [raw] = document.raw_properties.as_slice() else {
        return None;
    };
    let names = document
        .instances()
        .filter(|instance| instance.class_name == raw.class_name.as_str())
        .map(|instance| instance.properties["Name"].to_text())
        .collect();
    return Some((names, raw.payload.clone()));
}

#[test]
fn unknown_properties_stay_with_their_instances() {
    // Breadth first, the tree's order differs from the one the file lists the parts in
    let mut document =
        binary::decode(&parts_with_unknown_property(&[(0, -1), (1, 0), (2, 1)])).expect("decode");
    let read = binary::decode(&binary::encode(&document)).expect("decode");
    let (names, payload) = unknown_values(&read).expect("the property is kept");
    assert_eq!(names.as_bytes(), payload);

    // Another part in place of a removed one has no value in the payload
    document.remove(2);
    document.insert("Part", None).expect("part");
    let read = binary::decode(&binary::encode(&document)).expect("decode");
    assert_eq!(unknown_values(&read), None);
}

#[test]
fn a_rebuilt_document_keeps_unknown_properties_with_their_instances() {
    let source =
        binary::decode(&parts_with_unknown_property(&[(0, -1), (1, 0), (2, 1)])).expect("decode");
    let mut rebuilt = xml::decode(&xml::encode(&source)).expect("decode");
    rebuilt.copy_unknown_data(&source);
    let read = binary::decode(&binary::encode(&rebuilt)).expect("decode");
    let (names, payload) = unknown_values(&read).expect("the property is kept");
    assert_eq!(names.as_bytes(), payload);
}

#[test]
fn xml_references_reach_their_target_when_other_ids_are_missing() {
    let doc = br#"<roblox>
        <Item class="Folder"><Properties><string name="Name">No ID</string></Properties></Item>
        <Item class="ObjectValue" referent="A">
            <Properties><Ref name="Value">B</Ref><Ref name="Other">C</Ref></Properties>
        </Item>
        <Item class="Part" referent="B"/>
        <Item class="Part" referent="C"/>
        <Item class="Part" referent="C"/>
    </roblox>"#;
    let read = xml::decode(doc).expect("decode");
    let value = read
        .instances()
        .find(|instance| instance.class_name == "ObjectValue")
        .expect("value");
    let Variant::Ref(Some(target)) = value.properties["Value"] else {
        panic!("the reference is resolved");
    };
    assert_eq!(
        read.get(target).map(|part| &part.class_name),
        Some(&"Part".into())
    );
    assert_eq!(
        read.instances().nth(2).map(|part| part.referent()),
        Some(target)
    );

    // Two instances share this ID, so it can't tell which one is meant
    assert_eq!(value.properties["Other"], Variant::Ref(None));
}

#[test]
fn xml_keeps_the_line_endings_of_scripts() {
    let source = "print(1)\r\nprint(2 < 3)\rprint(3)\n";
    let mut document = Document::new();
    let script = document.insert("Script", None).expect("script");
    document
        .get_mut(script)
        .expect("script exists")
        .properties
        .insert("Source", Variant::String(source.to_owned()));
    let read = xml::decode(&xml::encode(&document)).expect("decode");
    let script = read.instances().next().expect("script");
    assert_eq!(
        script.properties["Source"],
        Variant::String(source.to_owned())
    );
}

#[test]
fn xml_writes_links_as_content_only_where_a_property_holds_content() {
    let link = "https://example.com/page";
    let mut document = Document::new();
    let value = document.insert("StringValue", None).expect("value");
    let sky = document.insert("Sky", None).expect("sky");
    for (instance, name) in [(value, "Value"), (value, "Name"), (sky, "SkyboxBk")] {
        document
            .get_mut(instance)
            .expect("instance")
            .properties
            .insert(name, Variant::String(link.to_owned()));
    }
    let text = String::from_utf8(xml::encode(&document)).expect("text");
    assert!(text.contains(&format!("<string name=\"Value\">{link}</string>")));
    assert!(text.contains(&format!("<string name=\"Name\">{link}</string>")));
    assert!(text.contains("<Content name=\"SkyboxBk\">"));

    // A link to a script is content, not the text of one
    let mut document = Document::new();
    let script = document.insert("Script", None).expect("script");
    let instance = document.get_mut(script).expect("script exists");
    instance
        .properties
        .insert("LinkedSource", Variant::String(String::new()));
    let text = String::from_utf8(xml::encode(&document)).expect("text");
    assert!(text.contains("<Content name=\"LinkedSource\">"));
}

#[test]
fn a_place_written_from_xml_marks_its_services() {
    let mut place = Document::new();
    for class_name in ["Workspace", "Chat", "HttpService", "AvatarSettings"] {
        place.insert(class_name, None).expect("root");
    }
    let workspace = place.instances().next().expect("workspace").referent();
    // An instance further down is no service of the place, whatever its class
    place.insert("Teams", Some(workspace)).expect("teams");

    let file = convert(&xml::encode(&place), AssetKind::Rbxl).expect("to binary");
    let read = binary::decode(&file).expect("decode");
    let services: Vec<(&str, bool)> = read
        .instances()
        .map(|instance| (instance.class_name.as_str(), instance.is_service))
        .collect();
    assert_eq!(
        services,
        [
            ("Workspace", true),
            ("Chat", true),
            ("HttpService", true),
            ("AvatarSettings", true),
            ("Teams", false)
        ]
    );

    // A place saved whole has its services under the DataModel
    let mut whole = Document::new();
    let game = whole.insert("DataModel", None).expect("game");
    let workspace = whole.insert("Workspace", Some(game)).expect("workspace");
    whole.insert("Part", Some(workspace)).expect("part");
    let read = xml::decode(&xml::encode(&whole)).expect("decode");
    let services: Vec<bool> = read.instances().map(|child| child.is_service).collect();
    assert_eq!(services, [false, true, false]);

    // A model has no services, whatever its instances are called
    let mut model = Document::new();
    model.insert("HttpService", None).expect("root");
    let read = xml::decode(&xml::encode(&model)).expect("decode");
    assert!(!read.is_place());
}

#[test]
fn infinities_and_nan_survive_editing() {
    let vector = Variant::Vector3(Vector3 {
        x: f32::INFINITY,
        y: 2.0,
        z: f32::NEG_INFINITY,
    });
    assert_eq!(vector.edited(&vector.to_text()), vector);
    assert_eq!(
        Variant::Float64(0.0).edited("-Infinity"),
        Variant::Float64(f64::NEG_INFINITY)
    );
    assert_eq!(
        Variant::Vector2(Vector2::default())
            .edited("nan, 4")
            .to_text(),
        "NaN, 4"
    );
    let range = Variant::NumberRange(NumberRange {
        min: 0.0,
        max: f32::INFINITY,
    });
    assert_eq!(range.edited(&range.to_text()), range);

    // Only whole words are numbers, and whole numbers stay in their range
    assert_eq!(
        Variant::Float32(0.0).edited("info 5"),
        Variant::Float32(5.0)
    );
    assert_eq!(
        Variant::Float32(0.0).edited("banana 5"),
        Variant::Float32(5.0)
    );
    assert_eq!(Variant::Int32(0).edited("inf"), Variant::Int32(i32::MAX));
}

#[test]
fn mixed_content_references_do_not_swap() {
    let mut document = Document::new();
    let first = document.insert("ImageLabel", None).expect("first");
    let second = document.insert("ImageLabel", None).expect("second");
    let target = document.insert("EditableImage", None).expect("target");
    for (instance, content) in [
        (first, Content::ExternalObject(Some(7))),
        (second, Content::Object(Some(target))),
    ] {
        document
            .get_mut(instance)
            .expect("instance")
            .properties
            .insert("ImageContent", Variant::Content(content));
    }
    let read = binary::decode(&binary::encode(&document)).expect("decode");
    let contents: Vec<&Variant> = read
        .instances()
        .filter_map(|instance| instance.properties.get("ImageContent"))
        .collect();
    assert_eq!(
        contents,
        [
            &Variant::Content(Content::Object(None)),
            &Variant::Content(Content::Object(Some(target)))
        ]
    );
}

/// Run something that should take well under a second, and fail if it takes
/// time in proportion to the square of its input
fn assert_quick<T>(name: &str, run: impl FnOnce() -> T) -> T {
    let start = std::time::Instant::now();
    let result = run();
    let elapsed = start.elapsed();
    assert!(elapsed.as_secs() < 5, "{name} took {elapsed:?}");
    return result;
}

#[test]
fn crafted_binary_files_are_read_in_linear_time() {
    // A chain of instances, linked from the deepest up
    let count = 200_000;
    let referents: Vec<i32> = (0..count).collect();
    let links: Vec<(i32, i32)> = referents.iter().rev().map(|&i| (i, i - 1)).collect();
    let chain = chunks(&[
        (b"INST", inst_chunk(0, "Folder", &referents)),
        (b"PRNT", prnt_chunk(&links)),
    ]);
    let read = assert_quick("a chain", || binary::decode(&chain)).expect("decode");
    assert_eq!(read.roots().count(), 1);

    // Metadata entries with a different name each
    let mut meta = (count as u32).to_le_bytes().to_vec();
    for index in 0..count {
        meta.extend_from_slice(&8_u32.to_le_bytes());
        meta.extend_from_slice(format!("{index:08}").as_bytes());
        meta.extend_from_slice(&0_u32.to_le_bytes());
    }
    let metadata = chunks(&[(b"META", meta)]);
    let read = assert_quick("metadata", || binary::decode(&metadata)).expect("decode");
    assert_eq!(read.metadata.len(), count as usize);

    // One large shared string that every instance uses
    let users = 20_000;
    let mut strings = 0_u32.to_le_bytes().to_vec();
    strings.extend_from_slice(&1_u32.to_le_bytes());
    strings.extend_from_slice(&[0; 16]);
    strings.extend_from_slice(&(1_u32 << 20).to_le_bytes());
    strings.extend(vec![7; 1 << 20]);
    let referents: Vec<i32> = (0..users).collect();
    let shared = chunks(&[
        (b"SSTR", strings),
        (b"INST", inst_chunk(0, "UnionOperation", &referents)),
        (
            b"PROP",
            prop_chunk(0, "MeshData2", 0x1c, &vec![0; 4 * users as usize]),
        ),
    ]);
    let read = assert_quick("a shared string", || binary::decode(&shared)).expect("decode");
    assert_eq!(read.len(), users as usize);

    // Writing it reads the string's bytes only once too
    assert_eq!(
        assert_quick("listing it", || read.shared_strings()).len(),
        1
    );
    let binary_file = assert_quick("writing it as binary", || binary::encode(&read));
    let xml_file = assert_quick("writing it as XML", || xml::encode(&read));
    assert_eq!(binary::decode(&binary_file).as_ref(), Ok(&read));
    assert_eq!(xml::decode(&xml_file).as_ref(), Ok(&read));
}

#[test]
fn unknown_properties_are_written_in_linear_time() {
    let referents: Vec<i32> = (0..200_000).collect();
    let mut entries = vec![(b"INST", inst_chunk(0, "Part", &referents))];
    for index in 0..5_000 {
        entries.push((b"PROP", prop_chunk(0, &format!("{index}"), 0x7f, b"")));
    }
    let read = binary::decode(&chunks(&entries)).expect("decode");
    let mut copy = read.clone();
    copy.copy_unknown_data(&read);
    for document in [read, copy] {
        let written = assert_quick("unknown properties", || binary::encode(&document));
        let read = binary::decode(&written).expect("decode");
        assert_eq!(read.raw_properties.len(), 5_000);
    }
}

/// Whether reading fails because the document would take too much memory
fn is_too_large(read: Result<Document, super::RbxError>) -> bool {
    return matches!(read, Err(super::RbxError::Malformed(detail)) if detail.contains("memory"));
}

#[test]
fn small_binary_files_do_not_take_gigabytes() {
    // Instances
    let referents: Vec<i32> = (0..5_000_000).collect();
    let file = packed_chunks(&[(b"INST", inst_chunk(0, "Folder", &referents))]);
    assert!(file.len() < 200_000);
    assert!(is_too_large(binary::decode(&file)));

    // One byte for each value
    let count = 100_000;
    let referents: Vec<i32> = (0..count as i32).collect();
    let mut entries = vec![(b"INST", inst_chunk(0, "Part", &referents))];
    for index in 0..300 {
        let name = format!("{index}");
        entries.push((b"PROP", prop_chunk(0, &name, 0x02, &vec![0; count])));
    }
    assert!(is_too_large(binary::decode(&packed_chunks(&entries))));

    // Chunks of a kind this doesn't know, each of 64 MiB in Zstandard blocks
    // that repeat a zero 128 KiB times
    let mut frame = b"\x28\xb5\x2f\xfd\0\x38".to_vec();
    for index in 0..512 {
        frame.extend([2 | u8::from(index == 511), 0, 16, 0]);
    }
    let mut file = chunks(&[]);
    for _ in 0..17 {
        file.extend_from_slice(b"SIGN");
        file.extend_from_slice(&(frame.len() as u32).to_le_bytes());
        file.extend_from_slice(&(64_u32 << 20).to_le_bytes());
        file.extend_from_slice(&0_u32.to_le_bytes());
        file.extend_from_slice(&frame);
    }
    assert!(file.len() < 100_000);
    assert!(is_too_large(binary::decode(&file)));

    // A long name, which XML repeats for every instance
    let name = "a".repeat(1 << 20);
    let file = packed_chunks(&[
        (b"INST", inst_chunk(0, "Part", &referents)),
        (b"PROP", prop_chunk(0, &name, 0x02, &vec![0; count])),
    ]);
    assert!(is_too_large(binary::decode(&file)));
}

#[test]
fn small_files_do_not_grow_to_gigabytes_as_binary() {
    // One instance has properties, which binary stores for every other one
    let count = 40_000;
    let names: Vec<String> = (0..2_000).map(|index| index.to_string()).collect();
    let properties: String = names
        .iter()
        .map(|name| format!("<bool name=\"{name}\">true</bool>"))
        .collect();
    let text = format!(
        "<roblox><Item class=\"Part\"><Properties>{properties}</Properties></Item>{}</roblox>",
        "<Item class=\"Part\"/>".repeat(count)
    );
    assert!(is_too_large(xml::decode(text.as_bytes())));

    // In a binary file, two lists of instances can have one class
    let referents: Vec<i32> = (1..=count as i32).collect();
    let mut entries = vec![
        (b"INST", inst_chunk(0, "Part", &referents)),
        (b"INST", inst_chunk(0, "Part", &[0])),
    ];
    for name in &names {
        entries.push((b"PROP", prop_chunk(0, name, 0x02, &[1])));
    }
    assert!(is_too_large(binary::decode(&packed_chunks(&entries))));
}

#[test]
fn small_compressed_xml_files_do_not_take_gigabytes() {
    use std::io::Write;

    let text = format!("<roblox>{}</roblox>", "<a/>".repeat(3_000_000));
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    encoder.write_all(text.as_bytes()).expect("compress");
    let file = encoder.finish().expect("compress");
    assert!(file.len() < 200_000);
    assert!(is_too_large(decode(&file)));
}

#[test]
fn a_model_keeps_the_order_of_its_roots() {
    let mut model = Document::new();
    for (class_name, name) in [("Part", "A"), ("Folder", "B"), ("Part", "C")] {
        let root = model.insert(class_name, None).expect("root");
        let instance = model.get_mut(root).expect("root exists");
        instance
            .properties
            .insert("Name", Variant::String(name.to_owned()));
    }
    let names = |document: &Document| -> Vec<String> {
        document
            .roots()
            .map(|root| root.properties["Name"].to_text())
            .collect()
    };
    let file = binary::encode(&model);
    let read = binary::decode(&file).expect("decode");
    assert_eq!(names(&read), ["A", "B", "C"]);
    assert_eq!(binary::encode(&read), file);
    let as_xml = xml::decode(&xml::encode(&read)).expect("decode");
    assert_eq!(names(&as_xml), ["A", "B", "C"]);

    // One the file gives no place comes last
    let file = chunks(&[
        (b"INST", inst_chunk(0, "Part", &[0, 1])),
        (b"INST", inst_chunk(1, "Folder", &[2, 3])),
        (b"PRNT", prnt_chunk(&[(3, -1), (2, 3), (1, -1)])),
    ]);
    let read = binary::decode(&file).expect("decode");
    let roots: Vec<i32> = read.roots().map(super::Instance::referent).collect();
    assert_eq!(roots, [3, 1, 0]);
}

#[test]
fn an_instance_without_a_shared_string_does_not_get_another_ones() {
    let mut document = Document::new();
    let first = document.insert("UnionOperation", None).expect("first");
    document.insert("UnionOperation", None).expect("second");
    document
        .get_mut(first)
        .expect("first exists")
        .properties
        .insert(
            "MeshData2",
            Variant::SharedString(b"mesh".as_slice().into()),
        );
    let read = binary::decode(&binary::encode(&document)).expect("decode");
    let values: Vec<&Variant> = read
        .instances()
        .map(|instance| &instance.properties["MeshData2"])
        .collect();
    assert_eq!(
        values,
        [
            &Variant::SharedString(b"mesh".as_slice().into()),
            &Variant::SharedString([].into())
        ]
    );
}

#[test]
fn xml_does_not_point_external_content_at_an_instance_of_its_own() {
    let mut document = Document::new();
    document.insert("Folder", None).expect("folder");
    let label = document.insert("ImageLabel", None).expect("label");
    document
        .get_mut(label)
        .expect("label exists")
        .properties
        .insert(
            "ImageContent",
            Variant::Content(Content::ExternalObject(Some(0))),
        );
    let read = xml::decode(&xml::encode(&document)).expect("decode");
    assert_eq!(
        read.get(label).expect("label").properties["ImageContent"],
        Variant::Content(Content::Object(None))
    );
}

#[test]
fn binary_links_that_repeat_or_loop_leave_a_tree() {
    let file = chunks(&[
        (b"INST", inst_chunk(0, "Folder", &[0, 1, 2, 3])),
        // The last link of an instance counts, and one closing a loop does not
        (
            b"PRNT",
            prnt_chunk(&[(1, 0), (2, 1), (0, 2), (3, 0), (3, 2), (2, 2)]),
        ),
        (b"END\0", b"</roblox>".to_vec()),
    ]);
    let read = binary::decode(&file).expect("decode");
    let reached: usize = read
        .roots()
        .map(|root| read.descendants(root.referent()).len())
        .sum();
    assert_eq!(reached, read.len(), "every instance is under a root");
    assert_eq!(read.get(3).and_then(super::Instance::parent), Some(2));
    assert_eq!(read.get(2).map(super::Instance::children), Some(&[3][..]));
}
