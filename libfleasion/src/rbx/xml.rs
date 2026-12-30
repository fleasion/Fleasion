//! The XML model and place formats, `.rbxmx` and `.rbxlx`

use std::collections::HashMap;
use std::collections::hash_map::Entry;
use std::fmt::Write as _;
use std::io::BufRead;
use std::sync::Arc;

use base64::Engine;
use base64::engine::general_purpose::STANDARD as BASE64;
use md5::{Digest, Md5};
use quick_xml::events::{BytesStart, Event};
use quick_xml::{Reader, XmlVersion};

use super::budget::{Budget, INSTANCE_SIZE, VALUE_SIZE};
use super::shared_strings::SharedStrings;
use super::variant::{
    Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint, Content,
    CustomPhysicalProperties, EnumValue, Faces, Font, NumberRange, NumberSequence,
    NumberSequenceKeypoint, PhysicalProperties, Ray, Rect, SecurityCapabilities, UDim, UDim2,
    UniqueId, Vector2, Vector2int16, Vector3, Vector3int16,
};
use super::{Document, Instance, Names, RbxError, Referent, Variant};

use super::BINARY_STRING_PROPERTIES;

/// The string property that holds a script
const SCRIPT_PROPERTY: &str = "Source";

/// String properties that are legacy Content, written as `<Content><url>`.
/// Newer properties have the Content type instead, which a document tells
/// apart, so this list no longer grows
const CONTENT_PROPERTIES: [&str; 49] = [
    "ActivatedCursorIcon",
    "Animation",
    "AnimationId",
    "Asset",
    "AssetId",
    "BottomImage",
    "CageMeshId",
    "CameraButtonIcon",
    "ColorMap",
    "CursorIcon",
    "FallbackImage",
    "Graphic",
    "HSRAssetId",
    "HoverImage",
    "Icon",
    "Image",
    "LinkedSource",
    "MeshID",
    "MeshId",
    "MetalnessMap",
    "MidImage",
    "MoonTextureId",
    "MouseIcon",
    "NormalMap",
    "Outfit1",
    "Outfit2",
    "PackageId",
    "PackageIdSerialize",
    "PantsTemplate",
    "PressedImage",
    "ReferenceMeshId",
    "RoughnessMap",
    "ShirtTemplate",
    "SkyboxBk",
    "SkyboxDn",
    "SkyboxFt",
    "SkyboxLf",
    "SkyboxRt",
    "SkyboxUp",
    "SoundId",
    "SunTextureId",
    "TemporaryCageMeshId",
    "TemporaryReferenceId",
    "Texture",
    "TextureID",
    "TextureId",
    "TexturePack",
    "TopImage",
    "Video",
];

const FACE_NAMES: [&str; 6] = ["Right", "Top", "Back", "Left", "Bottom", "Front"];
const AXIS_NAMES: [&str; 3] = ["X", "Y", "Z"];

/// The deepest indentation written. Without a limit, a deeply nested
/// document's file would grow with the square of its depth
const MAX_INDENTATION: usize = 64;

// Writing

/// Format a float for XML: the shortest text that reads back as the same
/// value, in exponent form when very large or small
fn float_text<T: Into<f64> + Copy + std::fmt::Display + std::fmt::LowerExp>(value: T) -> String {
    let wide: f64 = value.into();
    if wide.is_nan() {
        return "NAN".to_owned();
    }
    if wide.is_infinite() {
        return if wide > 0.0 { "INF" } else { "-INF" }.to_owned();
    }
    let magnitude = wide.abs();
    if magnitude != 0.0 && !(1e-5..1e16).contains(&magnitude) {
        return format!("{value:e}");
    }
    return format!("{value}");
}

fn referent_text(referent: Referent) -> String {
    format!("RBX{:032X}", referent as u32)
}

/// Whether text has characters XML 1.0 cannot hold
fn has_invalid_xml_chars(text: &str) -> bool {
    text.chars().any(|character| {
        (u32::from(character) < 0x20 && !matches!(character, '\t' | '\n' | '\r'))
            || matches!(character, '\u{fffe}' | '\u{ffff}')
    })
}

fn escape_text(text: &str, output: &mut String) {
    let bytes = text.as_bytes();
    if memchr::memchr3(b'&', b'<', b'>', bytes).is_none() && memchr::memchr(b'\r', bytes).is_none()
    {
        output.push_str(text);
        return;
    }
    for character in text.chars() {
        match character {
            '&' => output.push_str("&amp;"),
            '<' => output.push_str("&lt;"),
            '>' => output.push_str("&gt;"),
            '\r' => output.push_str("&#13;"),
            _ => output.push(character),
        }
    }
}

fn escape_attribute(text: &str, output: &mut String) {
    let bytes = text.as_bytes();
    let plain = memchr::memchr3(b'&', b'<', b'>', bytes).is_none()
        && memchr::memchr3(b'"', b'\t', b'\n', bytes).is_none()
        && memchr::memchr(b'\r', bytes).is_none();
    if plain {
        output.push_str(text);
        return;
    }
    for character in text.chars() {
        match character {
            '&' => output.push_str("&amp;"),
            '<' => output.push_str("&lt;"),
            '>' => output.push_str("&gt;"),
            '"' => output.push_str("&quot;"),
            '\t' => output.push_str("&#9;"),
            '\n' => output.push_str("&#10;"),
            '\r' => output.push_str("&#13;"),
            _ => output.push(character),
        }
    }
}

/// Indented XML output, one tab per level
struct XmlWriter {
    output: String,
    depth: usize,
}

impl XmlWriter {
    fn indent(&mut self) {
        for _ in 0..self.depth.min(MAX_INDENTATION) {
            self.output.push('\t');
        }
    }

    fn tag(&mut self, name: &str, attributes: &[(&str, &str)]) {
        self.output.push('<');
        self.output.push_str(name);
        for (key, value) in attributes {
            let _ = write!(self.output, " {key}=\"");
            escape_attribute(value, &mut self.output);
            self.output.push('"');
        }
        self.output.push('>');
    }

    fn open(&mut self, name: &str, attributes: &[(&str, &str)]) {
        self.indent();
        self.tag(name, attributes);
        self.output.push('\n');
        self.depth += 1;
    }

    fn close(&mut self, name: &str) {
        self.depth -= 1;
        self.indent();
        let _ = writeln!(self.output, "</{name}>");
    }

    fn leaf(&mut self, name: &str, attributes: &[(&str, &str)], text: &str) {
        self.indent();
        self.tag(name, attributes);
        escape_text(text, &mut self.output);
        let _ = writeln!(self.output, "</{name}>");
    }

    /// A leaf whose text needs no escaping, such as base64
    fn plain_leaf(&mut self, name: &str, attributes: &[(&str, &str)], text: &str) {
        self.indent();
        self.tag(name, attributes);
        self.output.push_str(text);
        let _ = writeln!(self.output, "</{name}>");
    }

    /// A leaf of base64, encoded straight into the output
    fn base64_leaf(&mut self, name: &str, attributes: &[(&str, &str)], bytes: &[u8]) {
        self.indent();
        self.tag(name, attributes);
        BASE64.encode_string(bytes, &mut self.output);
        let _ = writeln!(self.output, "</{name}>");
    }

    fn cdata_leaf(&mut self, name: &str, attributes: &[(&str, &str)], text: &str) {
        // XML readers turn a plain carriage return into a line feed, and
        // CDATA has no way to escape one
        if text.contains("]]>") || text.contains('\r') || text.is_empty() {
            self.leaf(name, attributes, text);
            return;
        }
        self.indent();
        self.tag(name, attributes);
        let _ = writeln!(self.output, "<![CDATA[{text}]]></{name}>");
    }

    /// An element of named float fields
    fn floats(&mut self, name: &str, property: &str, fields: &[(&str, f32)]) {
        self.open(name, &[("name", property)]);
        for (field, value) in fields {
            self.leaf(field, &[], &float_text(*value));
        }
        self.close(name);
    }

    fn cframe_fields(&mut self, cframe: &CFrame) {
        let position = cframe.position;
        for (field, value) in [("X", position.x), ("Y", position.y), ("Z", position.z)] {
            self.leaf(field, &[], &float_text(value));
        }
        for (row, values) in cframe.orientation.iter().enumerate() {
            for (column, value) in values.iter().enumerate() {
                self.leaf(&format!("R{row}{column}"), &[], &float_text(*value));
            }
        }
    }

    fn content_child(&mut self, tag: &str, text: Option<&str>) {
        match text {
            Some(text) => self.leaf(tag, &[], text),
            None => self.leaf("null", &[], ""),
        }
    }
}

/// What writing one document needs besides the output
struct Context<'a> {
    document: &'a Document,
    shared: SharedStrings<'a>,
    /// The base64 MD5 that references each shared string
    shared_keys: Vec<String>,
}

impl<'a> Context<'a> {
    fn reference(&self, referent: Option<Referent>) -> String {
        match referent.filter(|referent| self.document.get(*referent).is_some()) {
            Some(referent) => referent_text(referent),
            None => "null".to_owned(),
        }
    }

    fn share(&mut self, bytes: &'a [u8]) -> &str {
        let index = self.shared.add(bytes) as usize;
        if index == self.shared_keys.len() {
            self.shared_keys.push(BASE64.encode(Md5::digest(bytes)));
        }
        return &self.shared_keys[index];
    }
}

fn write_property<'a>(
    xml: &mut XmlWriter,
    context: &mut Context<'a>,
    name: &str,
    value: &'a Variant,
) {
    let attributes = [("name", name)];
    match value {
        Variant::String(text) => {
            if BINARY_STRING_PROPERTIES.contains(&name) || has_invalid_xml_chars(text) {
                xml.base64_leaf("BinaryString", &attributes, text.as_bytes());
            } else if name == SCRIPT_PROPERTY {
                xml.cdata_leaf("ProtectedString", &attributes, text);
            } else if CONTENT_PROPERTIES.contains(&name) {
                xml.open("Content", &attributes);
                xml.content_child("url", (!text.is_empty()).then_some(text.as_str()));
                xml.close("Content");
            } else {
                xml.leaf("string", &attributes, text);
            }
        }
        Variant::BinaryString(bytes) | Variant::Bytecode(bytes) => {
            xml.base64_leaf("BinaryString", &attributes, bytes);
        }
        Variant::Bool(value) => {
            xml.leaf("bool", &attributes, if *value { "true" } else { "false" })
        }
        Variant::Int32(value) => xml.leaf("int", &attributes, &value.to_string()),
        Variant::Float32(value) => xml.leaf("float", &attributes, &float_text(*value)),
        Variant::Float64(value) => xml.leaf("double", &attributes, &float_text(*value)),
        Variant::UDim(udim) => {
            xml.open("UDim", &attributes);
            xml.leaf("S", &[], &float_text(udim.scale));
            xml.leaf("O", &[], &udim.offset.to_string());
            xml.close("UDim");
        }
        Variant::UDim2(UDim2 { x, y }) => {
            xml.open("UDim2", &attributes);
            xml.leaf("XS", &[], &float_text(x.scale));
            xml.leaf("XO", &[], &x.offset.to_string());
            xml.leaf("YS", &[], &float_text(y.scale));
            xml.leaf("YO", &[], &y.offset.to_string());
            xml.close("UDim2");
        }
        Variant::Ray(Ray { origin, direction }) => {
            xml.open("Ray", &attributes);
            for (part, vector) in [("origin", origin), ("direction", direction)] {
                xml.open(part, &[]);
                for (field, value) in [("X", vector.x), ("Y", vector.y), ("Z", vector.z)] {
                    xml.leaf(field, &[], &float_text(value));
                }
                xml.close(part);
            }
            xml.close("Ray");
        }
        Variant::Faces(faces) => {
            xml.open("Faces", &attributes);
            xml.leaf("faces", &[], &faces.bits.to_string());
            xml.close("Faces");
        }
        Variant::Axes(axes) => {
            xml.open("Axes", &attributes);
            xml.leaf("axes", &[], &axes.bits.to_string());
            xml.close("Axes");
        }
        Variant::BrickColor(color) => {
            xml.leaf("BrickColor", &attributes, &color.number.to_string());
        }
        Variant::Color3(color) => {
            xml.floats(
                "Color3",
                name,
                &[("R", color.r), ("G", color.g), ("B", color.b)],
            );
        }
        Variant::Vector2(vector) => {
            xml.floats("Vector2", name, &[("X", vector.x), ("Y", vector.y)])
        }
        Variant::Vector3(vector) => {
            xml.floats(
                "Vector3",
                name,
                &[("X", vector.x), ("Y", vector.y), ("Z", vector.z)],
            );
        }
        Variant::Vector2int16(Vector2int16 { x, y }) => {
            xml.open("Vector2int16", &attributes);
            xml.leaf("X", &[], &x.to_string());
            xml.leaf("Y", &[], &y.to_string());
            xml.close("Vector2int16");
        }
        Variant::Vector3int16(Vector3int16 { x, y, z }) => {
            xml.open("Vector3int16", &attributes);
            xml.leaf("X", &[], &x.to_string());
            xml.leaf("Y", &[], &y.to_string());
            xml.leaf("Z", &[], &z.to_string());
            xml.close("Vector3int16");
        }
        Variant::CFrame(cframe) => {
            xml.open("CoordinateFrame", &attributes);
            xml.cframe_fields(cframe);
            xml.close("CoordinateFrame");
        }
        Variant::OptionalCFrame(cframe) => {
            xml.open("OptionalCoordinateFrame", &attributes);
            if let Some(cframe) = cframe {
                xml.open("CFrame", &[]);
                xml.cframe_fields(cframe);
                xml.close("CFrame");
            }
            xml.close("OptionalCoordinateFrame");
        }
        Variant::Enum(item) => xml.leaf("token", &attributes, &item.value.to_string()),
        Variant::Ref(referent) => xml.leaf("Ref", &attributes, &context.reference(*referent)),
        Variant::NumberSequence(sequence) => {
            let mut text = String::new();
            for keypoint in &sequence.keypoints {
                let _ = write!(
                    text,
                    "{} {} {} ",
                    float_text(keypoint.time),
                    float_text(keypoint.value),
                    float_text(keypoint.envelope)
                );
            }
            xml.leaf("NumberSequence", &attributes, &text);
        }
        Variant::ColorSequence(sequence) => {
            let mut text = String::new();
            for keypoint in &sequence.keypoints {
                let color = keypoint.color;
                let _ = write!(
                    text,
                    "{} {} {} {} 0 ",
                    float_text(keypoint.time),
                    float_text(color.r),
                    float_text(color.g),
                    float_text(color.b)
                );
            }
            xml.leaf("ColorSequence", &attributes, &text);
        }
        Variant::NumberRange(NumberRange { min, max }) => {
            let text = format!("{} {} ", float_text(*min), float_text(*max));
            xml.leaf("NumberRange", &attributes, &text);
        }
        Variant::Rect(Rect { min, max }) => {
            xml.open("Rect2D", &attributes);
            for (part, vector) in [("min", min), ("max", max)] {
                xml.open(part, &[]);
                xml.leaf("X", &[], &float_text(vector.x));
                xml.leaf("Y", &[], &float_text(vector.y));
                xml.close(part);
            }
            xml.close("Rect2D");
        }
        Variant::PhysicalProperties(properties) => {
            xml.open("PhysicalProperties", &attributes);
            match properties {
                PhysicalProperties::Default { .. } => xml.leaf("CustomPhysics", &[], "false"),
                PhysicalProperties::Custom(custom) => {
                    xml.leaf("CustomPhysics", &[], "true");
                    for (field, value) in [
                        ("Density", custom.density),
                        ("Friction", custom.friction),
                        ("Elasticity", custom.elasticity),
                        ("FrictionWeight", custom.friction_weight),
                        ("ElasticityWeight", custom.elasticity_weight),
                        (
                            "AcousticAbsorption",
                            custom.acoustic_absorption.unwrap_or(1.0),
                        ),
                    ] {
                        xml.leaf(field, &[], &float_text(value));
                    }
                }
            }
            xml.close("PhysicalProperties");
        }
        Variant::Color3uint8(Color3uint8 { r, g, b }) => {
            let packed = 0xff00_0000 | u32::from(*r) << 16 | u32::from(*g) << 8 | u32::from(*b);
            xml.leaf("Color3uint8", &attributes, &packed.to_string());
        }
        Variant::Int64(value) => xml.leaf("int64", &attributes, &value.to_string()),
        Variant::SharedString(bytes) => {
            let key = context.share(bytes);
            xml.plain_leaf("SharedString", &attributes, key);
        }
        Variant::UniqueId(id) => xml.leaf("UniqueId", &attributes, &id.to_hex()),
        Variant::Font(font) => {
            xml.open("Font", &attributes);
            xml.open("Family", &[]);
            xml.content_child(
                "url",
                (!font.family.is_empty()).then_some(font.family.as_str()),
            );
            xml.close("Family");
            xml.leaf("Weight", &[], &font.weight.to_string());
            let style = match font.style {
                0 => "Normal".to_owned(),
                1 => "Italic".to_owned(),
                other => other.to_string(),
            };
            xml.leaf("Style", &[], &style);
            if !font.cached_face_id.is_empty() {
                xml.open("CachedFaceId", &[]);
                xml.content_child("url", Some(&font.cached_face_id));
                xml.close("CachedFaceId");
            }
            xml.close("Font");
        }
        Variant::SecurityCapabilities(capabilities) => {
            xml.leaf(
                "SecurityCapabilities",
                &attributes,
                &capabilities.bits.to_string(),
            );
        }
        Variant::Content(content) => {
            xml.open("Content", &attributes);
            match content {
                Content::Uri(uri) => xml.content_child("uri", Some(uri)),
                Content::Object(referent) => {
                    let text = context.reference(*referent);
                    xml.leaf("Ref", &[], &text);
                }
                // Its referent isn't one of this document's instances
                Content::ExternalObject(_) => xml.leaf("Ref", &[], "null"),
                Content::None | Content::Other(_) => xml.content_child("null", None),
            }
            xml.close("Content");
        }
    }
}

/// Write an instance and its descendants
fn write_instance<'a>(xml: &mut XmlWriter, context: &mut Context<'a>, referent: Referent) {
    // The instances left at each level, rather than a call for each, as a
    // document can nest deeper than the stack
    let mut levels: Vec<std::slice::Iter<'a, Referent>> = Vec::new();
    let mut next = Some(referent);
    loop {
        if let Some(instance) = next.and_then(|referent| context.document.get(referent)) {
            open_instance(xml, context, instance);
            levels.push(instance.children().iter());
        }
        let Some(level) = levels.last_mut() else {
            return;
        };
        next = level.next().copied();
        if next.is_none() {
            xml.close("Item");
            levels.pop();
        }
    }
}

/// Write an instance up to its children
fn open_instance<'a>(xml: &mut XmlWriter, context: &mut Context<'a>, instance: &'a Instance) {
    let referent = referent_text(instance.referent());
    xml.open(
        "Item",
        &[("class", &instance.class_name), ("referent", &referent)],
    );
    xml.open("Properties", &[]);
    for (name, value) in &instance.properties {
        write_property(xml, context, name, value);
    }
    xml.close("Properties");
}

/// Encode a document as an XML model or place
pub fn encode(document: &Document) -> Vec<u8> {
    let mut xml = XmlWriter {
        output: String::from("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"),
        depth: 0,
    };
    let mut context = Context {
        document,
        shared: SharedStrings::default(),
        shared_keys: Vec::new(),
    };
    xml.open(
        "roblox",
        &[
            ("xmlns:xmime", "http://www.w3.org/2005/05/xmlmime"),
            ("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance"),
            (
                "xsi:noNamespaceSchemaLocation",
                "http://www.roblox.com/roblox.xsd",
            ),
            ("version", "4"),
        ],
    );
    xml.leaf("External", &[], "null");
    xml.leaf("External", &[], "nil");
    for (key, value) in &document.metadata {
        xml.leaf("Meta", &[("name", key)], value);
    }
    let roots: Vec<Referent> = document.roots().map(|root| root.referent()).collect();
    for root in roots {
        write_instance(&mut xml, &mut context, root);
    }
    if !context.shared_keys.is_empty() {
        xml.open("SharedStrings", &[]);
        for (key, bytes) in context.shared_keys.iter().zip(&context.shared.strings) {
            xml.base64_leaf("SharedString", &[("md5", key)], bytes);
        }
        xml.close("SharedStrings");
    }
    xml.close("roblox");
    return xml.output.into_bytes();
}

// Reading

/// A parsed element: its local name, attributes, text and children
#[derive(Debug, Default)]
struct Element {
    name: String,
    attributes: Vec<(String, String)>,
    text: String,
    children: Vec<Element>,
}

/// What an element takes at most, besides its attributes and text: a list of
/// children starts with room for four
const ELEMENT_SIZE: usize = 4 * size_of::<Element>();

/// Drops the children one by one, as the ones nested in them could be deeper
/// than the stack
impl Drop for Element {
    fn drop(&mut self) {
        let mut pending = std::mem::take(&mut self.children);
        while let Some(mut element) = pending.pop() {
            pending.append(&mut element.children);
        }
    }
}

impl Element {
    fn attribute(&self, key: &str) -> Option<&str> {
        self.attributes
            .iter()
            .find(|(name, _)| name == key)
            .map(|(_, value)| value.as_str())
    }

    fn child(&self, name: &str) -> Option<&Self> {
        self.children
            .iter()
            .find(|child| child.name.eq_ignore_ascii_case(name))
    }

    fn children_named<'a>(&'a self, name: &'a str) -> impl Iterator<Item = &'a Self> {
        self.children.iter().filter(move |child| child.name == name)
    }

    fn child_text(&self, name: &str) -> Option<&str> {
        self.child(name).map(|child| child.text.trim())
    }
}

fn malformed(error: impl std::fmt::Display) -> RbxError {
    RbxError::Malformed(format!("invalid XML: {error}"))
}

fn local_name(name: &str) -> String {
    name.rsplit(':').next().unwrap_or_default().to_owned()
}

fn start_element(start: &BytesStart<'_>, budget: &mut Budget) -> Result<Element, RbxError> {
    budget.charge(1, ELEMENT_SIZE)?;
    let mut element = Element::default();
    element.name = local_name(start.local_name().as_ref());
    for attribute in start.attributes() {
        let attribute = attribute.map_err(malformed)?;
        let key = local_name(attribute.key.local_name().as_ref());
        let value = attribute
            .normalized_value(XmlVersion::Implicit1_0)
            .map_err(malformed)?;
        element.attributes.push((key, value.into_owned()));
    }
    budget.charge(element.attributes.capacity(), size_of::<(String, String)>())?;
    return Ok(element);
}

/// Parse XML into elements. A DTD or an entity other than the predefined
/// ones and character references is refused, so nothing can expand
fn parse(text: &str, budget: &mut Budget) -> Result<Element, RbxError> {
    let mut reader = Reader::from_str(text);
    let mut stack: Vec<Element> = Vec::new();
    let mut root: Option<Element> = None;
    loop {
        match reader.read_event().map_err(malformed)? {
            Event::Start(start) => stack.push(start_element(&start, budget)?),
            Event::Empty(start) => {
                let element = start_element(&start, budget)?;
                match stack.last_mut() {
                    Some(parent) => parent.children.push(element),
                    None => root = Some(element),
                }
            }
            Event::End(_) => {
                let element = stack.pop().ok_or_else(|| malformed("unmatched end tag"))?;
                match stack.last_mut() {
                    Some(parent) => parent.children.push(element),
                    None => root = Some(element),
                }
            }
            Event::Text(text) => {
                if let Some(element) = stack.last_mut() {
                    element.text.push_str(&text.xml10_content());
                }
            }
            Event::CData(data) => {
                if let Some(element) = stack.last_mut() {
                    element.text.push_str(&data.xml10_content());
                }
            }
            Event::GeneralRef(reference) => {
                let character = match reference.resolve_char_ref().map_err(malformed)? {
                    Some(character) => character,
                    None => match reference.as_ref() {
                        "amp" => '&',
                        "lt" => '<',
                        "gt" => '>',
                        "quot" => '"',
                        "apos" => '\'',
                        other => return Err(malformed(format!("unknown entity &{other};"))),
                    },
                };
                if let Some(element) = stack.last_mut() {
                    element.text.push(character);
                }
            }
            Event::DocType(_) => return Err(malformed("a DTD is not allowed")),
            Event::Eof => break,
            Event::Comment(_) | Event::Decl(_) | Event::PI(_) => {}
        }
    }
    if !stack.is_empty() {
        return Err(malformed("unclosed element"));
    }
    return root.ok_or_else(|| malformed("no root element"));
}

/// The elements a Roblox document's root holds
const DOCUMENT_ELEMENTS: [&str; 4] = ["Item", "External", "Meta", "SharedStrings"];

/// Whether data is one well-formed `roblox` element, with nothing but
/// whitespace, comments and one declaration before it around it. With
/// `require_document`, the root must also hold one of [`DOCUMENT_ELEMENTS`].
/// Reads events only, without building a tree
pub(super) fn has_roblox_root(data: &[u8], require_document: bool) -> bool {
    let Ok(text) = std::str::from_utf8(data) else {
        return false;
    };
    let mut reader = Reader::from_str(text.trim_start_matches('\u{feff}'));
    let mut depth = 0usize;
    let mut seen_root = false;
    let mut has_content = false;
    loop {
        let (tag, opens) = match reader.read_event() {
            Ok(Event::Start(tag)) => (tag, true),
            Ok(Event::Empty(tag)) => (tag, false),
            Ok(Event::End(_)) => {
                depth = depth.saturating_sub(1);
                continue;
            }
            Ok(Event::Text(text)) if depth == 0 && !text.trim().is_empty() => return false,
            Ok(Event::Decl(declaration)) if seen_root || declaration.version().is_err() => {
                return false;
            }
            Ok(Event::Eof) => return seen_root && depth == 0 && (!require_document || has_content),
            Ok(Event::DocType(_)) | Err(_) => return false,
            Ok(_) => continue,
        };
        let name = tag.local_name();
        match depth {
            0 if seen_root || name.as_ref() != "roblox" => return false,
            0 => seen_root = true,
            1 if DOCUMENT_ELEMENTS.contains(&name.as_ref()) => has_content = true,
            _ => {}
        }
        if opens {
            depth += 1;
        }
    }
}

/// Parse a Roblox XML document's root element
fn parse_roblox(data: &[u8], budget: &mut Budget) -> Result<Element, RbxError> {
    let text = std::str::from_utf8(data).map_err(malformed)?;
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let root = parse(text, budget)?;
    if root.name != "roblox" {
        return Err(RbxError::Malformed(
            "the XML root is not a Roblox document".to_owned(),
        ));
    }
    return Ok(root);
}

fn parse_f32(text: &str) -> Option<f32> {
    let text = text.trim();
    match text.to_ascii_lowercase().as_str() {
        "inf" | "+inf" | "infinity" => Some(f32::INFINITY),
        "-inf" | "-infinity" => Some(f32::NEG_INFINITY),
        "nan" | "-nan" => Some(f32::NAN),
        _ => text.parse().ok(),
    }
}

fn parse_f64(text: &str) -> Option<f64> {
    let text = text.trim();
    match text.to_ascii_lowercase().as_str() {
        "inf" | "+inf" | "infinity" => Some(f64::INFINITY),
        "-inf" | "-infinity" => Some(f64::NEG_INFINITY),
        "nan" | "-nan" => Some(f64::NAN),
        _ => text.parse().ok(),
    }
}

/// An integer in decimal, wrapped to the target width when out of range
fn parse_integer(text: &str) -> Option<i128> {
    text.trim().parse().ok()
}

fn decode_base64(text: &str) -> Vec<u8> {
    let compact: String = text
        .chars()
        .filter(|character| !character.is_ascii_whitespace())
        .collect();
    return BASE64
        .decode(compact.as_bytes())
        .unwrap_or_else(|_| text.trim().as_bytes().to_vec());
}

fn float_field(element: &Element, name: &str, default: f32) -> f32 {
    element
        .child_text(name)
        .and_then(parse_f32)
        .unwrap_or(default)
}

fn vector3(element: &Element) -> Vector3 {
    Vector3 {
        x: float_field(element, "X", 0.0),
        y: float_field(element, "Y", 0.0),
        z: float_field(element, "Z", 0.0),
    }
}

fn vector2(element: &Element) -> Vector2 {
    Vector2 {
        x: float_field(element, "X", 0.0),
        y: float_field(element, "Y", 0.0),
    }
}

fn cframe(element: &Element) -> CFrame {
    let mut cframe = CFrame {
        position: vector3(element),
        orientation: CFrame::IDENTITY,
    };
    for (row, values) in cframe.orientation.iter_mut().enumerate() {
        for (column, value) in values.iter_mut().enumerate() {
            *value = float_field(element, &format!("R{row}{column}"), *value);
        }
    }
    return cframe;
}

fn mask(element: &Element, child: &str, names: &[&str]) -> u8 {
    if let Some(value) = element.child_text(child).and_then(parse_integer) {
        return value as u8;
    }
    let mut mask = 0;
    for part in element.text.split(',') {
        if let Some(bit) = names
            .iter()
            .position(|name| name.eq_ignore_ascii_case(part.trim()))
        {
            mask |= 1 << bit;
        }
    }
    return mask;
}

/// The text of a content-like child: `<url>`, `<uri>`, or empty for `<null>`
fn content_text(element: &Element) -> Option<String> {
    ["uri", "url"]
        .iter()
        .find_map(|tag| element.child(tag))
        .map(|child| child.text.clone())
        .or_else(|| element.children.is_empty().then(|| element.text.clone()))
}

fn floats(text: &str) -> Vec<f32> {
    text.split_whitespace().filter_map(parse_f32).collect()
}

fn color_from_packed(packed: u32) -> [u8; 3] {
    [(packed >> 16) as u8, (packed >> 8) as u8, packed as u8]
}

/// What reading one document needs besides the elements
struct ReadContext<'a> {
    /// The instance each ID names, or `None` for an ID several of them have,
    /// which can't tell which one is meant
    referents: HashMap<&'a str, Option<Referent>>,
    shared: HashMap<String, Arc<[u8]>>,
}

impl ReadContext<'_> {
    fn reference(&self, text: &str) -> Option<Referent> {
        return self.referents.get(text.trim()).copied().flatten();
    }
}

/// A property's value from its element, or `None` to skip it
fn read_property(element: &Element, context: &ReadContext<'_>) -> Option<Variant> {
    let text = element.text.as_str();
    let trimmed = text.trim();
    let value = match element.name.to_ascii_lowercase().as_str() {
        "string" | "protectedstring" => Variant::String(text.to_owned()),
        "binarystring" => Variant::BinaryString(decode_base64(text)),
        "content" => {
            if let Some(reference) = element.child("Ref") {
                Variant::Content(Content::Object(context.reference(&reference.text)))
            } else if let Some(uri) = element.child("uri") {
                Variant::Content(Content::Uri(uri.text.clone()))
            } else if let Some(url) = element.child("url") {
                Variant::String(url.text.clone())
            } else if element
                .attribute("name")
                .is_some_and(|name| name.ends_with("Content"))
            {
                Variant::Content(Content::None)
            } else {
                Variant::String(String::new())
            }
        }
        "bool" => Variant::Bool(matches!(
            trimmed.to_ascii_lowercase().as_str(),
            "true" | "1"
        )),
        "int" => Variant::Int32(parse_integer(text)? as i32),
        "int64" => Variant::Int64(parse_integer(text)? as i64),
        "float" => Variant::Float32(parse_f32(text)?),
        "double" => Variant::Float64(parse_f64(text)?),
        "token" => Variant::Enum(EnumValue {
            value: parse_integer(text)? as u32,
        }),
        "brickcolor" => Variant::BrickColor(BrickColor {
            number: parse_integer(text)? as u32,
        }),
        "securitycapabilities" => Variant::SecurityCapabilities(SecurityCapabilities {
            bits: parse_integer(text)? as u64,
        }),
        "color3" => {
            if element.children.is_empty() {
                let [r, g, b] = color_from_packed(parse_integer(text)? as u32);
                Variant::Color3(Color3 {
                    r: f32::from(r) / 255.0,
                    g: f32::from(g) / 255.0,
                    b: f32::from(b) / 255.0,
                })
            } else {
                Variant::Color3(Color3 {
                    r: float_field(element, "R", 0.0),
                    g: float_field(element, "G", 0.0),
                    b: float_field(element, "B", 0.0),
                })
            }
        }
        "color3uint8" => {
            if element.children.is_empty() {
                let [r, g, b] = color_from_packed(parse_integer(text)? as u32);
                Variant::Color3uint8(Color3uint8 { r, g, b })
            } else {
                let channel = |name| {
                    element
                        .child_text(name)
                        .and_then(parse_integer)
                        .unwrap_or(0) as u8
                };
                Variant::Color3uint8(Color3uint8 {
                    r: channel("R"),
                    g: channel("G"),
                    b: channel("B"),
                })
            }
        }
        "vector2" => Variant::Vector2(vector2(element)),
        "vector3" => Variant::Vector3(vector3(element)),
        "vector2int16" | "vector3int16" => {
            let field = |name| {
                element
                    .child_text(name)
                    .and_then(parse_integer)
                    .unwrap_or(0) as i16
            };
            if element.name.eq_ignore_ascii_case("vector2int16") {
                Variant::Vector2int16(Vector2int16 {
                    x: field("X"),
                    y: field("Y"),
                })
            } else {
                Variant::Vector3int16(Vector3int16 {
                    x: field("X"),
                    y: field("Y"),
                    z: field("Z"),
                })
            }
        }
        "coordinateframe" => Variant::CFrame(cframe(element)),
        "optionalcoordinateframe" => Variant::OptionalCFrame(element.child("CFrame").map(cframe)),
        "udim" => Variant::UDim(UDim {
            scale: float_field(element, "S", 0.0),
            offset: element.child_text("O").and_then(parse_integer).unwrap_or(0) as i32,
        }),
        "udim2" => {
            let offset = |name| {
                element
                    .child_text(name)
                    .and_then(parse_integer)
                    .unwrap_or(0) as i32
            };
            Variant::UDim2(UDim2 {
                x: UDim {
                    scale: float_field(element, "XS", 0.0),
                    offset: offset("XO"),
                },
                y: UDim {
                    scale: float_field(element, "YS", 0.0),
                    offset: offset("YO"),
                },
            })
        }
        "ray" => Variant::Ray(Ray {
            origin: element.child("origin").map(vector3).unwrap_or_default(),
            direction: element.child("direction").map(vector3).unwrap_or_default(),
        }),
        "faces" => Variant::Faces(Faces {
            bits: mask(element, "faces", &FACE_NAMES),
        }),
        "axes" => Variant::Axes(Axes {
            bits: mask(element, "axes", &AXIS_NAMES),
        }),
        "ref" => Variant::Ref(context.reference(text)),
        "numbersequence" => Variant::NumberSequence(NumberSequence {
            keypoints: floats(text)
                .as_chunks::<3>()
                .0
                .iter()
                .map(|values| NumberSequenceKeypoint {
                    time: values[0],
                    value: values[1],
                    envelope: values[2],
                })
                .collect(),
        }),
        "colorsequence" => Variant::ColorSequence(ColorSequence {
            keypoints: floats(text)
                .as_chunks::<5>()
                .0
                .iter()
                .map(|values| ColorSequenceKeypoint {
                    time: values[0],
                    color: Color3 {
                        r: values[1],
                        g: values[2],
                        b: values[3],
                    },
                })
                .collect(),
        }),
        "numberrange" => {
            let values = floats(text);
            Variant::NumberRange(NumberRange {
                min: values.first().copied().unwrap_or(0.0),
                max: values.get(1).copied().unwrap_or(0.0),
            })
        }
        "rect2d" => Variant::Rect(Rect {
            min: element.child("min").map(vector2).unwrap_or_default(),
            max: element.child("max").map(vector2).unwrap_or_default(),
        }),
        "physicalproperties" => {
            let custom = element
                .child_text("CustomPhysics")
                .is_some_and(|value| value.eq_ignore_ascii_case("true"));
            if custom {
                Variant::PhysicalProperties(PhysicalProperties::Custom(CustomPhysicalProperties {
                    density: float_field(element, "Density", 0.0),
                    friction: float_field(element, "Friction", 0.0),
                    elasticity: float_field(element, "Elasticity", 0.0),
                    friction_weight: float_field(element, "FrictionWeight", 0.0),
                    elasticity_weight: float_field(element, "ElasticityWeight", 0.0),
                    acoustic_absorption: element
                        .child_text("AcousticAbsorption")
                        .and_then(parse_f32),
                }))
            } else {
                Variant::PhysicalProperties(PhysicalProperties::Default {
                    acoustic_absorption: false,
                })
            }
        }
        "sharedstring" => {
            Variant::SharedString(context.shared.get(trimmed).cloned().unwrap_or_default())
        }
        "uniqueid" => Variant::UniqueId(UniqueId::from_hex(trimmed)?),
        "font" => {
            let style = element.child_text("Style").unwrap_or("Normal");
            Variant::Font(Font {
                family: element
                    .child("Family")
                    .and_then(content_text)
                    .unwrap_or_default(),
                weight: element
                    .child_text("Weight")
                    .and_then(parse_integer)
                    .unwrap_or(400) as u16,
                style: match style {
                    "Normal" => 0,
                    "Italic" => 1,
                    other => parse_integer(other).unwrap_or(0) as u8,
                },
                cached_face_id: element
                    .child("CachedFaceId")
                    .and_then(content_text)
                    .unwrap_or_default(),
            })
        }
        _ => return None,
    };
    return Some(value);
}

/// Every Item under an element, in document order, each with its parent's
/// place in the list. An Item's place is its instance's referent
fn items(root: &Element) -> Vec<(&Element, Option<Referent>)> {
    let mut items = Vec::new();
    // The elements left at each level, as Items can nest deeper than the stack
    let mut levels = vec![(root.children.iter(), None)];
    while let Some((elements, parent)) = levels.last_mut() {
        let Some(item) = elements.find(|element| element.name == "Item") else {
            levels.pop();
            continue;
        };
        let referent = items.len() as Referent;
        items.push((item, *parent));
        levels.push((item.children.iter(), Some(referent)));
    }
    return items;
}

/// Decode an XML model or place
pub fn decode(data: &[u8]) -> Result<Document, RbxError> {
    decode_within(data, Budget::for_file(data.len()))
}

/// Decode an XML model or place, taking no more memory than `budget`
pub(super) fn decode_within(data: &[u8], mut budget: Budget) -> Result<Document, RbxError> {
    let root = parse_roblox(data, &mut budget)?;

    let mut shared = HashMap::new();
    if let Some(section) = root.child("SharedStrings") {
        for string in section.children_named("SharedString") {
            if let Some(key) = string.attribute("md5") {
                shared.insert(key.to_owned(), decode_base64(&string.text).into());
            }
        }
    }

    let items = items(&root);
    budget.charge(items.len(), INSTANCE_SIZE)?;
    let mut referents = HashMap::new();
    for (referent, (item, _)) in (0..).zip(&items) {
        let Some(text) = item.attribute("referent") else {
            continue;
        };
        match referents.entry(text.trim()) {
            Entry::Vacant(entry) => {
                entry.insert(Some(referent));
            }
            Entry::Occupied(mut entry) => {
                entry.insert(None);
            }
        }
    }
    let context = ReadContext { referents, shared };

    let mut document = Document::new();
    document.extend_metadata(root.children_named("Meta").map(|meta| {
        let key = meta.attribute("name").unwrap_or("Meta");
        (key.to_owned(), meta.text.trim().to_owned())
    }));

    // Instances share the names of their classes and properties
    let mut names = Names::default();
    for (referent, (item, parent)) in (0..).zip(items) {
        let class_name = names.get(item.attribute("class").unwrap_or("Folder"));
        document.insert_with_referent(class_name, referent, parent)?;
        let Some(properties) = item.child("Properties") else {
            continue;
        };
        budget.charge(properties.children.len(), VALUE_SIZE)?;
        let properties = properties
            .children
            .iter()
            .filter_map(|property| {
                let name = property.attribute("name").filter(|name| !name.is_empty())?;
                return Some((names.get(name), read_property(property, &context)?));
            })
            .collect();
        if let Some(instance) = document.get_mut(referent) {
            instance.properties = properties;
        }
    }
    budget.check_columns(document.instances().map(|instance| {
        let names = instance.properties.keys();
        return (&instance.class_name, 1, names);
    }))?;
    mark_services(&mut document);
    return Ok(document);
}

/// Mark a place's services, which binary files do and XML ones do not: its
/// top-level instances, or the ones under its DataModel. Roblox may make a
/// second copy of a service that is not marked
fn mark_services(document: &mut Document) {
    if !document.is_place() {
        return;
    }
    let services: Vec<Referent> = document
        .instances()
        .filter(|instance| {
            let parent = instance.parent().and_then(|parent| document.get(parent));
            return parent.map_or(instance.class_name != "DataModel", |parent| {
                parent.parent().is_none() && parent.class_name == "DataModel"
            });
        })
        .map(Instance::referent)
        .collect();
    for service in services {
        if let Some(instance) = document.get_mut(service) {
            instance.is_service = true;
        }
    }
}

/// Whether an XML document is a place: whether one of its instances is of
/// a class only places hold. Reads elements only until one tells, so a
/// place usually stops at its first few, and a model is read to its end
pub(crate) fn is_place(data: &mut dyn BufRead) -> bool {
    let mut reader = Reader::from_reader(data);
    let mut buffer = Vec::new();
    loop {
        let item = match reader.read_event_into(&mut buffer) {
            Ok(Event::Start(start) | Event::Empty(start)) => {
                (start.local_name().as_ref() == "Item").then(|| item_class(&start))
            }
            Ok(Event::Eof) | Err(_) => return false,
            Ok(_) => None,
        };
        if let Some(Some(class)) = item
            && super::PLACE_CLASSES.contains(&class.as_str())
        {
            return true;
        }
        buffer.clear();
    }
}

/// An `Item` element's class attribute
fn item_class(start: &BytesStart<'_>) -> Option<String> {
    let attribute = start.try_get_attribute("class").ok()??;
    return Some(
        attribute
            .normalized_value(XmlVersion::Implicit1_0)
            .ok()?
            .into_owned(),
    );
}
