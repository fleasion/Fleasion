//! Property values and the types they are made of

use std::fmt;
use std::str::FromStr;
use std::sync::Arc;

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::{RbxError, Referent};

/// A property value's type. Its name matches the type names used by Roblox's
/// own APIs, and [`Format::binary_id`] is its type in the binary format.
/// Python's members keep these names, as the value classes do
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Format {
    /// Text
    String,
    /// Bytes that may not be text
    BinaryString,
    /// True or false
    Bool,
    /// A 32-bit integer
    Int32,
    /// A single-precision number
    Float32,
    /// A double-precision number
    Float64,
    /// A GUI length on one axis
    UDim,
    /// A GUI size or position
    UDim2,
    /// A half-line
    Ray,
    /// A set of faces
    Faces,
    /// A set of axes
    Axes,
    /// A palette color
    BrickColor,
    /// A color with channels from 0 to 1
    Color3,
    /// A 2D vector
    Vector2,
    /// A 3D vector
    Vector3,
    /// A 2D vector in whole numbers
    Vector2int16,
    /// A position and rotation
    CFrame,
    /// An enum item
    Enum,
    /// An instance in the document, or none
    Ref,
    /// A 3D vector in whole numbers
    Vector3int16,
    /// Numbers over a lifetime
    NumberSequence,
    /// Colors over a lifetime
    ColorSequence,
    /// A range of numbers
    NumberRange,
    /// A rectangle
    Rect,
    /// A part's physical properties
    PhysicalProperties,
    /// A color with channels from 0 to 255
    Color3uint8,
    /// A 64-bit integer
    Int64,
    /// Bytes stored once in the document and shared
    SharedString,
    /// Compiled Luau bytecode
    Bytecode,
    /// A position and rotation, or none
    OptionalCFrame,
    /// An instance's unique ID
    UniqueId,
    /// A text font
    Font,
    /// Script permissions
    SecurityCapabilities,
    /// An asset or instance a property points at
    Content,
}

/// The XML tag names that differ from a format's own name, lowercased
const XML_TAGS: [(&str, Format); 8] = [
    ("protectedstring", Format::String),
    ("int", Format::Int32),
    ("float", Format::Float32),
    ("double", Format::Float64),
    ("token", Format::Enum),
    ("coordinateframe", Format::CFrame),
    ("optionalcoordinateframe", Format::OptionalCFrame),
    ("rect2d", Format::Rect),
];

impl Format {
    /// The format a type name stands for, in any case: its own name, such
    /// as `Vector3`, or the tag XML documents write it with, such as
    /// `CoordinateFrame` or `token`. Surrounding whitespace is ignored
    pub fn from_name(name: &str) -> Option<Self> {
        let name = name.trim();
        if let Some(format) = Self::ALL
            .into_iter()
            .find(|format| format.name().eq_ignore_ascii_case(name))
        {
            return Some(format);
        }
        let lowered = name.to_ascii_lowercase();
        return XML_TAGS
            .into_iter()
            .find(|(tag, _)| *tag == lowered)
            .map(|(_, format)| format);
    }
}

impl Format {
    /// Every format, in the order of their binary type IDs
    pub const ALL: [Self; 34] = [
        Self::String,
        Self::BinaryString,
        Self::Bool,
        Self::Int32,
        Self::Float32,
        Self::Float64,
        Self::UDim,
        Self::UDim2,
        Self::Ray,
        Self::Faces,
        Self::Axes,
        Self::BrickColor,
        Self::Color3,
        Self::Vector2,
        Self::Vector3,
        Self::Vector2int16,
        Self::CFrame,
        Self::Enum,
        Self::Ref,
        Self::Vector3int16,
        Self::NumberSequence,
        Self::ColorSequence,
        Self::NumberRange,
        Self::Rect,
        Self::PhysicalProperties,
        Self::Color3uint8,
        Self::Int64,
        Self::SharedString,
        Self::Bytecode,
        Self::OptionalCFrame,
        Self::UniqueId,
        Self::Font,
        Self::SecurityCapabilities,
        Self::Content,
    ];

    /// The format's name, as Roblox's APIs spell it
    pub const fn name(self) -> &'static str {
        match self {
            Self::String => "String",
            Self::BinaryString => "BinaryString",
            Self::Bool => "Bool",
            Self::Int32 => "Int32",
            Self::Float32 => "Float32",
            Self::Float64 => "Float64",
            Self::UDim => "UDim",
            Self::UDim2 => "UDim2",
            Self::Ray => "Ray",
            Self::Faces => "Faces",
            Self::Axes => "Axes",
            Self::BrickColor => "BrickColor",
            Self::Color3 => "Color3",
            Self::Vector2 => "Vector2",
            Self::Vector3 => "Vector3",
            Self::Vector2int16 => "Vector2int16",
            Self::CFrame => "CFrame",
            Self::Enum => "Enum",
            Self::Ref => "Ref",
            Self::Vector3int16 => "Vector3int16",
            Self::NumberSequence => "NumberSequence",
            Self::ColorSequence => "ColorSequence",
            Self::NumberRange => "NumberRange",
            Self::Rect => "Rect",
            Self::PhysicalProperties => "PhysicalProperties",
            Self::Color3uint8 => "Color3uint8",
            Self::Int64 => "Int64",
            Self::SharedString => "SharedString",
            Self::Bytecode => "Bytecode",
            Self::OptionalCFrame => "OptionalCFrame",
            Self::UniqueId => "UniqueId",
            Self::Font => "Font",
            Self::SecurityCapabilities => "SecurityCapabilities",
            Self::Content => "Content",
        }
    }

    /// The type ID of a property chunk holding values of this format. Text
    /// and binary strings share one, as do both ways of storing a CFrame
    pub const fn binary_id(self) -> u8 {
        match self {
            Self::String | Self::BinaryString => 0x01,
            Self::Bool => 0x02,
            Self::Int32 => 0x03,
            Self::Float32 => 0x04,
            Self::Float64 => 0x05,
            Self::UDim => 0x06,
            Self::UDim2 => 0x07,
            Self::Ray => 0x08,
            Self::Faces => 0x09,
            Self::Axes => 0x0a,
            Self::BrickColor => 0x0b,
            Self::Color3 => 0x0c,
            Self::Vector2 => 0x0d,
            Self::Vector3 => 0x0e,
            Self::Vector2int16 => 0x0f,
            Self::CFrame => 0x10,
            Self::Enum => 0x12,
            Self::Ref => 0x13,
            Self::Vector3int16 => 0x14,
            Self::NumberSequence => 0x15,
            Self::ColorSequence => 0x16,
            Self::NumberRange => 0x17,
            Self::Rect => 0x18,
            Self::PhysicalProperties => 0x19,
            Self::Color3uint8 => 0x1a,
            Self::Int64 => 0x1b,
            Self::SharedString => 0x1c,
            Self::Bytecode => 0x1d,
            Self::OptionalCFrame => 0x1e,
            Self::UniqueId => 0x1f,
            Self::Font => 0x20,
            Self::SecurityCapabilities => 0x21,
            Self::Content => 0x22,
        }
    }
}

impl fmt::Display for Format {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.name())
    }
}

impl FromStr for Format {
    type Err = RbxError;

    fn from_str(name: &str) -> Result<Self, Self::Err> {
        Self::ALL
            .into_iter()
            .find(|format| format.name() == name)
            .ok_or_else(|| RbxError::Invalid(format!("unknown property format {name:?}")))
    }
}

/// A Python class in `libfleasion.rbx` for a small value type: frozen,
/// compared by value, with every field readable
macro_rules! value_class {
    ($item:item) => {
        #[cfg_attr(
            feature = "python",
            pyclass(module = "libfleasion.rbx", frozen, eq, get_all, from_py_object)
        )]
        $item
    };
}

value_class! {
    /// A point or direction in 2D space
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct Vector2 {
        /// The horizontal component
        pub x: f32,
        /// The vertical component
        pub y: f32,
    }
}

value_class! {
    /// A point or direction in 3D space
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct Vector3 {
        /// The component along the X axis
        pub x: f32,
        /// The component along the Y axis
        pub y: f32,
        /// The component along the Z axis
        pub z: f32,
    }
}

value_class! {
    /// A point in 2D space, in whole numbers
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct Vector2int16 {
        /// The horizontal component
        pub x: i16,
        /// The vertical component
        pub y: i16,
    }
}

value_class! {
    /// A point in 3D space, in whole numbers
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct Vector3int16 {
        /// The component along the X axis
        pub x: i16,
        /// The component along the Y axis
        pub y: i16,
        /// The component along the Z axis
        pub z: i16,
    }
}

value_class! {
    /// A color, with each channel from 0 to 1
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct Color3 {
        /// The red channel
        pub r: f32,
        /// The green channel
        pub g: f32,
        /// The blue channel
        pub b: f32,
    }
}

value_class! {
    /// A color, with each channel from 0 to 255
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct Color3uint8 {
        /// The red channel
        pub r: u8,
        /// The green channel
        pub g: u8,
        /// The blue channel
        pub b: u8,
    }
}

value_class! {
    /// A length in one dimension of a GUI: a fraction of the parent's size
    /// plus a number of pixels
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct UDim {
        /// The fraction of the parent's size
        pub scale: f32,
        /// The pixels added to it
        pub offset: i32,
    }
}

value_class! {
    /// A size or position in a GUI: a [`UDim`] on each axis
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct UDim2 {
        /// The horizontal length
        pub x: UDim,
        /// The vertical length
        pub y: UDim,
    }
}

value_class! {
    /// A half-line from a point in a direction
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct Ray {
        /// Where the ray starts
        pub origin: Vector3,
        /// Where it points, and how far
        pub direction: Vector3,
    }
}

value_class! {
    /// A set of a part's faces, as bits from the lowest: right, top, back,
    /// left, bottom and front
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct Faces {
        /// The faces in the set, one bit each
        pub bits: u8,
    }
}

value_class! {
    /// A set of axes, as bits from the lowest: X, Y and Z
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct Axes {
        /// The axes in the set, one bit each
        pub bits: u8,
    }
}

value_class! {
    /// One of Roblox's named part colors, by its number in the palette
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct BrickColor {
        /// The color's number, such as 194 for Medium stone grey
        pub number: u32,
    }
}

impl Default for BrickColor {
    /// Medium stone grey, the color Roblox gives a part by default
    fn default() -> Self {
        Self { number: 194 }
    }
}

value_class! {
    /// An item of a Roblox enum, by its value. The enum it belongs to is
    /// known from the property, not stored
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct EnumValue {
        /// The item's value in its enum
        pub value: u32,
    }
}

value_class! {
    /// The permissions a script or instance has, as bits
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct SecurityCapabilities {
        /// The capabilities granted, one bit each
        pub bits: u64,
    }
}

value_class! {
    /// A position and a rotation matrix, row by row
    #[derive(Clone, Copy, Debug, PartialEq)]
    pub struct CFrame {
        /// Where the frame's origin is
        pub position: Vector3,
        /// The rotation, as the rows of a 3 by 3 matrix
        pub orientation: [[f32; 3]; 3],
    }
}

impl CFrame {
    /// A rotation matrix that does not rotate
    pub const IDENTITY: [[f32; 3]; 3] = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]];

    /// A frame from the twelve numbers [`CFrame::components`] gives
    pub const fn from_components(components: [f32; 12]) -> Self {
        let [x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22] = components;
        return Self {
            position: Vector3 { x, y, z },
            orientation: [[r00, r01, r02], [r10, r11, r12], [r20, r21, r22]],
        };
    }
}

#[cfg_attr(feature = "python", pymethods)]
impl CFrame {
    /// The position, then the rotation matrix row by row: X, Y, Z, R00,
    /// R01, R02, R10, R11, R12, R20, R21 and R22, as Roblox's
    /// `CFrame:GetComponents` gives them
    pub const fn components(&self) -> [f32; 12] {
        let Vector3 { x, y, z } = self.position;
        let [[r00, r01, r02], [r10, r11, r12], [r20, r21, r22]] = self.orientation;
        return [x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22];
    }
}

impl Default for CFrame {
    fn default() -> Self {
        Self {
            position: Vector3::default(),
            orientation: Self::IDENTITY,
        }
    }
}

value_class! {
    /// A point of a [`NumberSequence`]
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct NumberSequenceKeypoint {
        /// Where the point is in the sequence, from 0 to 1
        pub time: f32,
        /// The number at that point
        pub value: f32,
        /// How far a particle's number may stray from it either way
        pub envelope: f32,
    }
}

value_class! {
    /// Numbers that change over a lifetime, such as a particle's size
    #[derive(Clone, Debug, Default, PartialEq)]
    pub struct NumberSequence {
        /// The points, by time
        pub keypoints: Vec<NumberSequenceKeypoint>,
    }
}

value_class! {
    /// A point of a [`ColorSequence`]
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct ColorSequenceKeypoint {
        /// Where the point is in the sequence, from 0 to 1
        pub time: f32,
        /// The color at that point
        pub color: Color3,
    }
}

value_class! {
    /// Colors that change over a lifetime, such as a particle's color
    #[derive(Clone, Debug, Default, PartialEq)]
    pub struct ColorSequence {
        /// The points, by time
        pub keypoints: Vec<ColorSequenceKeypoint>,
    }
}

value_class! {
    /// A range of numbers
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct NumberRange {
        /// The smallest number in the range
        pub min: f32,
        /// The largest number in the range
        pub max: f32,
    }
}

value_class! {
    /// A rectangle in 2D space, by two opposite corners
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct Rect {
        /// The top left corner
        pub min: Vector2,
        /// The bottom right corner
        pub max: Vector2,
    }
}

value_class! {
    /// Custom physical properties, as a part's material overrides them
    #[derive(Clone, Copy, Debug, Default, PartialEq)]
    pub struct CustomPhysicalProperties {
        /// Mass per unit of volume
        pub density: f32,
        /// How much the part resists sliding
        pub friction: f32,
        /// How much the part bounces
        pub elasticity: f32,
        /// How much the part's friction counts against another's
        pub friction_weight: f32,
        /// How much the part's elasticity counts against another's
        pub elasticity_weight: f32,
        /// How much sound the part absorbs, if the file stores it
        pub acoustic_absorption: Option<f32>,
    }
}

/// A part's physical properties: its material's, or custom ones
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum PhysicalProperties {
    /// The material's own properties. The flag is kept from files that set
    /// the acoustic absorption bit without custom properties
    Default {
        /// Whether the file sets the acoustic absorption bit
        acoustic_absorption: bool,
    },
    /// Properties that override the material's
    Custom(CustomPhysicalProperties),
}

value_class! {
    /// An ID unique to an instance, made when it was created
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
    pub struct UniqueId {
        /// A counter of the IDs made in that second
        pub index: u32,
        /// When the ID was made, in seconds since 2021
        pub time: u32,
        /// Random bits telling apart IDs made at once on different machines
        pub random: u64,
    }
}

impl UniqueId {
    /// An ID from the text [`UniqueId::to_hex`] gives, dashes allowed, or
    /// `None` when it is not 32 hexadecimal digits
    pub fn from_hex(text: &str) -> Option<Self> {
        let hex: String = text
            .trim()
            .chars()
            .filter(|&character| character != '-')
            .collect();
        if hex.len() != 32 || !hex.is_ascii() {
            return None;
        }
        let field = |range: std::ops::Range<usize>| u64::from_str_radix(&hex[range], 16).ok();
        return Some(Self {
            random: field(0..16)?.rotate_right(1),
            time: u32::try_from(field(16..24)?).ok()?,
            index: u32::try_from(field(24..32)?).ok()?,
        });
    }
}

#[cfg_attr(feature = "python", pymethods)]
impl UniqueId {
    /// The ID as XML documents write it: the random bits rotated left by
    /// one, the time and the index, as 32 hexadecimal digits
    pub fn to_hex(&self) -> String {
        return format!(
            "{:016x}{:08x}{:08x}",
            self.random.rotate_left(1),
            self.time,
            self.index
        );
    }
}

value_class! {
    /// A text font: a family, a weight and a style
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct Font {
        /// The asset URI of the font family
        pub family: String,
        /// How bold the text is, from 100 to 900 in steps of 100
        pub weight: u16,
        /// 0 for upright, or 1 for italic
        pub style: u8,
        /// The asset URI of the face the family resolved to when saved
        pub cached_face_id: String,
    }
}

impl Default for Font {
    fn default() -> Self {
        Self {
            family: String::new(),
            weight: 400,
            style: 0,
            cached_face_id: String::new(),
        }
    }
}

/// What a Content property points at
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub enum Content {
    /// Nothing
    #[default]
    None,
    /// An asset or file, by URI
    Uri(String),
    /// An instance in the same document
    Object(Option<Referent>),
    /// An instance outside the document
    ExternalObject(Option<Referent>),
    /// A source type this does not know, kept as its number
    Other(u32),
}

/// A property value
#[derive(Clone, Debug, PartialEq)]
pub enum Variant {
    /// Text
    String(String),
    /// Bytes, which may or may not be text
    BinaryString(Vec<u8>),
    /// True or false
    Bool(bool),
    /// A 32-bit integer
    Int32(i32),
    /// A single-precision number
    Float32(f32),
    /// A double-precision number
    Float64(f64),
    /// A GUI length on one axis
    UDim(UDim),
    /// A GUI size or position
    UDim2(UDim2),
    /// A half-line
    Ray(Ray),
    /// A set of faces
    Faces(Faces),
    /// A set of axes
    Axes(Axes),
    /// A palette color
    BrickColor(BrickColor),
    /// A color with channels from 0 to 1
    Color3(Color3),
    /// A 2D vector
    Vector2(Vector2),
    /// A 3D vector
    Vector3(Vector3),
    /// A 2D vector in whole numbers
    Vector2int16(Vector2int16),
    /// A position and rotation
    CFrame(CFrame),
    /// An enum item
    Enum(EnumValue),
    /// An instance in the document, or none
    Ref(Option<Referent>),
    /// A 3D vector in whole numbers
    Vector3int16(Vector3int16),
    /// Numbers over a lifetime
    NumberSequence(NumberSequence),
    /// Colors over a lifetime
    ColorSequence(ColorSequence),
    /// A range of numbers
    NumberRange(NumberRange),
    /// A rectangle
    Rect(Rect),
    /// A part's physical properties
    PhysicalProperties(PhysicalProperties),
    /// A color with channels from 0 to 255
    Color3uint8(Color3uint8),
    /// A 64-bit integer
    Int64(i64),
    /// Bytes stored once in a file and shared by every property that holds
    /// them, as they are here
    SharedString(Arc<[u8]>),
    /// Compiled Luau bytecode
    Bytecode(Vec<u8>),
    /// A position and rotation, or none
    OptionalCFrame(Option<CFrame>),
    /// An instance's unique ID
    UniqueId(UniqueId),
    /// A text font
    Font(Font),
    /// Script permissions
    SecurityCapabilities(SecurityCapabilities),
    /// An asset or instance a property points at
    Content(Content),
}

impl Variant {
    /// The value's format
    pub const fn format(&self) -> Format {
        match self {
            Self::String(_) => Format::String,
            Self::BinaryString(_) => Format::BinaryString,
            Self::Bool(_) => Format::Bool,
            Self::Int32(_) => Format::Int32,
            Self::Float32(_) => Format::Float32,
            Self::Float64(_) => Format::Float64,
            Self::UDim(_) => Format::UDim,
            Self::UDim2(_) => Format::UDim2,
            Self::Ray(_) => Format::Ray,
            Self::Faces(_) => Format::Faces,
            Self::Axes(_) => Format::Axes,
            Self::BrickColor(_) => Format::BrickColor,
            Self::Color3(_) => Format::Color3,
            Self::Vector2(_) => Format::Vector2,
            Self::Vector3(_) => Format::Vector3,
            Self::Vector2int16(_) => Format::Vector2int16,
            Self::CFrame(_) => Format::CFrame,
            Self::Enum(_) => Format::Enum,
            Self::Ref(_) => Format::Ref,
            Self::Vector3int16(_) => Format::Vector3int16,
            Self::NumberSequence(_) => Format::NumberSequence,
            Self::ColorSequence(_) => Format::ColorSequence,
            Self::NumberRange(_) => Format::NumberRange,
            Self::Rect(_) => Format::Rect,
            Self::PhysicalProperties(_) => Format::PhysicalProperties,
            Self::Color3uint8(_) => Format::Color3uint8,
            Self::Int64(_) => Format::Int64,
            Self::SharedString(_) => Format::SharedString,
            Self::Bytecode(_) => Format::Bytecode,
            Self::OptionalCFrame(_) => Format::OptionalCFrame,
            Self::UniqueId(_) => Format::UniqueId,
            Self::Font(_) => Format::Font,
            Self::SecurityCapabilities(_) => Format::SecurityCapabilities,
            Self::Content(_) => Format::Content,
        }
    }

    /// The value an instance without the property stores for it, when others
    /// of its class have it
    pub fn default_for(format: Format) -> Self {
        match format {
            Format::String => Self::String(String::new()),
            Format::BinaryString => Self::BinaryString(Vec::new()),
            Format::Bool => Self::Bool(false),
            Format::Int32 => Self::Int32(0),
            Format::Float32 => Self::Float32(0.0),
            Format::Float64 => Self::Float64(0.0),
            Format::UDim => Self::UDim(UDim::default()),
            Format::UDim2 => Self::UDim2(UDim2::default()),
            Format::Ray => Self::Ray(Ray::default()),
            Format::Faces => Self::Faces(Faces::default()),
            Format::Axes => Self::Axes(Axes::default()),
            Format::BrickColor => Self::BrickColor(BrickColor::default()),
            Format::Color3 => Self::Color3(Color3::default()),
            Format::Vector2 => Self::Vector2(Vector2::default()),
            Format::Vector3 => Self::Vector3(Vector3::default()),
            Format::Vector2int16 => Self::Vector2int16(Vector2int16::default()),
            Format::CFrame => Self::CFrame(CFrame::default()),
            Format::Enum => Self::Enum(EnumValue::default()),
            Format::Ref => Self::Ref(None),
            Format::Vector3int16 => Self::Vector3int16(Vector3int16::default()),
            Format::NumberSequence => Self::NumberSequence(NumberSequence::default()),
            Format::ColorSequence => Self::ColorSequence(ColorSequence::default()),
            Format::NumberRange => Self::NumberRange(NumberRange { min: 0.0, max: 1.0 }),
            Format::Rect => Self::Rect(Rect::default()),
            Format::PhysicalProperties => Self::PhysicalProperties(PhysicalProperties::Default {
                acoustic_absorption: false,
            }),
            Format::Color3uint8 => Self::Color3uint8(Color3uint8::default()),
            Format::Int64 => Self::Int64(0),
            Format::SharedString => Self::SharedString(Arc::default()),
            Format::Bytecode => Self::Bytecode(Vec::new()),
            Format::OptionalCFrame => Self::OptionalCFrame(None),
            Format::UniqueId => Self::UniqueId(UniqueId::default()),
            Format::Font => Self::Font(Font::default()),
            Format::SecurityCapabilities => {
                Self::SecurityCapabilities(SecurityCapabilities::default())
            }
            Format::Content => Self::Content(Content::None),
        }
    }
}
