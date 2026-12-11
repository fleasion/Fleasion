//! Property values and the types they are made of

use std::fmt;
use std::str::FromStr;

use super::{RbxError, Referent};

/// A property value's type. Its name matches the type names used by Roblox's
/// own APIs, and [`Format::binary_id`] is its type in the binary format
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Format {
    String,
    BinaryString,
    Bool,
    Int32,
    Float32,
    Float64,
    UDim,
    UDim2,
    Ray,
    Faces,
    Axes,
    BrickColor,
    Color3,
    Vector2,
    Vector3,
    Vector2int16,
    CFrame,
    Enum,
    Ref,
    Vector3int16,
    NumberSequence,
    ColorSequence,
    NumberRange,
    Rect,
    PhysicalProperties,
    Color3uint8,
    Int64,
    SharedString,
    Bytecode,
    OptionalCFrame,
    UniqueId,
    Font,
    SecurityCapabilities,
    Content,
}

impl Format {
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

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Vector2 {
    pub x: f32,
    pub y: f32,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Vector3 {
    pub x: f32,
    pub y: f32,
    pub z: f32,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Color3 {
    pub r: f32,
    pub g: f32,
    pub b: f32,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct UDim {
    pub scale: f32,
    pub offset: i32,
}

/// A position and a rotation matrix, row by row
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct CFrame {
    pub position: Vector3,
    pub orientation: [[f32; 3]; 3],
}

impl CFrame {
    pub const IDENTITY: [[f32; 3]; 3] = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]];
}

impl Default for CFrame {
    fn default() -> Self {
        Self {
            position: Vector3::default(),
            orientation: Self::IDENTITY,
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct NumberSequenceKeypoint {
    pub time: f32,
    pub value: f32,
    pub envelope: f32,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct ColorSequenceKeypoint {
    pub time: f32,
    pub color: Color3,
}

/// Custom physical properties, as a part's material overrides them
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct CustomPhysicalProperties {
    pub density: f32,
    pub friction: f32,
    pub elasticity: f32,
    pub friction_weight: f32,
    pub elasticity_weight: f32,
    pub acoustic_absorption: Option<f32>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum PhysicalProperties {
    /// The material's own properties. The flag is kept from files that set
    /// the acoustic absorption bit without custom properties
    Default {
        acoustic_absorption: bool,
    },
    Custom(CustomPhysicalProperties),
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct UniqueId {
    pub index: u32,
    pub time: u32,
    pub random: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Font {
    pub family: String,
    pub weight: u16,
    pub style: u8,
    pub cached_face_id: String,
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
    #[default]
    None,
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
    String(String),
    BinaryString(Vec<u8>),
    Bool(bool),
    Int32(i32),
    Float32(f32),
    Float64(f64),
    UDim(UDim),
    UDim2(UDim, UDim),
    Ray { origin: Vector3, direction: Vector3 },
    Faces(u8),
    Axes(u8),
    BrickColor(u32),
    Color3(Color3),
    Vector2(Vector2),
    Vector3(Vector3),
    Vector2int16([i16; 2]),
    CFrame(CFrame),
    Enum(u32),
    Ref(Option<Referent>),
    Vector3int16([i16; 3]),
    NumberSequence(Vec<NumberSequenceKeypoint>),
    ColorSequence(Vec<ColorSequenceKeypoint>),
    NumberRange { min: f32, max: f32 },
    Rect { min: Vector2, max: Vector2 },
    PhysicalProperties(PhysicalProperties),
    Color3uint8([u8; 3]),
    Int64(i64),
    SharedString(Vec<u8>),
    Bytecode(Vec<u8>),
    OptionalCFrame(Option<CFrame>),
    UniqueId(UniqueId),
    Font(Font),
    SecurityCapabilities(u64),
    Content(Content),
}

impl Variant {
    pub const fn format(&self) -> Format {
        match self {
            Self::String(_) => Format::String,
            Self::BinaryString(_) => Format::BinaryString,
            Self::Bool(_) => Format::Bool,
            Self::Int32(_) => Format::Int32,
            Self::Float32(_) => Format::Float32,
            Self::Float64(_) => Format::Float64,
            Self::UDim(_) => Format::UDim,
            Self::UDim2(..) => Format::UDim2,
            Self::Ray { .. } => Format::Ray,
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
            Self::NumberRange { .. } => Format::NumberRange,
            Self::Rect { .. } => Format::Rect,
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
            Format::UDim2 => Self::UDim2(UDim::default(), UDim::default()),
            Format::Ray => Self::Ray {
                origin: Vector3::default(),
                direction: Vector3::default(),
            },
            Format::Faces => Self::Faces(0),
            Format::Axes => Self::Axes(0),
            Format::BrickColor => Self::BrickColor(0),
            Format::Color3 => Self::Color3(Color3::default()),
            Format::Vector2 => Self::Vector2(Vector2::default()),
            Format::Vector3 => Self::Vector3(Vector3::default()),
            Format::Vector2int16 => Self::Vector2int16([0; 2]),
            Format::CFrame => Self::CFrame(CFrame::default()),
            Format::Enum => Self::Enum(0),
            Format::Ref => Self::Ref(None),
            Format::Vector3int16 => Self::Vector3int16([0; 3]),
            Format::NumberSequence => Self::NumberSequence(Vec::new()),
            Format::ColorSequence => Self::ColorSequence(Vec::new()),
            Format::NumberRange => Self::NumberRange { min: 0.0, max: 1.0 },
            Format::Rect => Self::Rect {
                min: Vector2::default(),
                max: Vector2::default(),
            },
            Format::PhysicalProperties => Self::PhysicalProperties(PhysicalProperties::Default {
                acoustic_absorption: false,
            }),
            Format::Color3uint8 => Self::Color3uint8([0; 3]),
            Format::Int64 => Self::Int64(0),
            Format::SharedString => Self::SharedString(Vec::new()),
            Format::Bytecode => Self::Bytecode(Vec::new()),
            Format::OptionalCFrame => Self::OptionalCFrame(None),
            Format::UniqueId => Self::UniqueId(UniqueId::default()),
            Format::Font => Self::Font(Font::default()),
            Format::SecurityCapabilities => Self::SecurityCapabilities(0),
            Format::Content => Self::Content(Content::None),
        }
    }
}
