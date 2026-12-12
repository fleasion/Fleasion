//! The Python side of property values: constructors, `repr`s and pickling
//! for the value classes, and the `PhysicalProperties` and `Content`
//! classes, which wrap Rust enums Python can't take as they are

use std::collections::HashMap;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;

use crate::python::enums::{EnumClass, PyEnum, py_enum};
use crate::python::enums::{add_property, add_static_method};
use crate::rbx::python::PyValue;
use crate::rbx::variant::{
    Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint, Content,
    CustomPhysicalProperties, EnumValue, Faces, Font, NumberRange, NumberSequence,
    NumberSequenceKeypoint, PhysicalProperties, Ray, Rect, SecurityCapabilities, UDim, UDim2,
    UniqueId, Vector2, Vector2int16, Vector3, Vector3int16,
};
use crate::rbx::{Format, Referent, Variant};

// Enums

impl PyEnum for Format {
    const NAME: &'static str = "Format";
    const MODULE: &'static str = "libfleasion.rbx";
    const DOC: &'static str =
        "A property value's type. Members and values are the type names Roblox's own APIs use.";
    const VARIANTS: &'static [Self] = &Self::ALL;

    /// The type name, as Roblox's APIs spell it
    fn member_name(self) -> String {
        self.name().to_owned()
    }

    /// The type name, as Roblox's APIs spell it
    fn value(self) -> &'static str {
        self.name()
    }

    fn extend_class(namespace: &Bound<'_, PyAny>) -> PyResult<()> {
        add_property(
            namespace,
            "default",
            "The value a property of the format holds when nothing set it, as an instance without the property stores it.",
            |format: Self| PyValue(Variant::default_for(format)),
        )?;
        return add_static_method(
            namespace,
            "from_name",
            "The format a type name stands for, in any case: its own name, such as `Vector3`, or the tag XML documents write it with, such as `CoordinateFrame` or `token`, or `None`.",
            |name: String| Self::from_name(&name),
        );
    }

    fn class_cell() -> &'static PyOnceLock<EnumClass> {
        static CLASS: PyOnceLock<EnumClass> = PyOnceLock::new();
        &CLASS
    }
}

py_enum!(Format);

// Vectors and colors

#[pymethods]
impl Vector2 {
    #[new]
    #[pyo3(signature = (x = 0.0, y = 0.0))]
    fn py_new(x: f32, y: f32) -> Self {
        Self { x, y }
    }

    fn __repr__(&self) -> String {
        format!("Vector2(x={:?}, y={:?})", self.x, self.y)
    }

    fn __getnewargs__(&self) -> (f32, f32) {
        (self.x, self.y)
    }
}

#[pymethods]
impl Vector3 {
    #[new]
    #[pyo3(signature = (x = 0.0, y = 0.0, z = 0.0))]
    fn py_new(x: f32, y: f32, z: f32) -> Self {
        Self { x, y, z }
    }

    pub(crate) fn __repr__(&self) -> String {
        format!("Vector3(x={:?}, y={:?}, z={:?})", self.x, self.y, self.z)
    }

    fn __getnewargs__(&self) -> (f32, f32, f32) {
        (self.x, self.y, self.z)
    }
}

#[pymethods]
impl Vector2int16 {
    #[new]
    #[pyo3(signature = (x = 0, y = 0))]
    fn py_new(x: i16, y: i16) -> Self {
        Self { x, y }
    }

    fn __repr__(&self) -> String {
        format!("Vector2int16(x={}, y={})", self.x, self.y)
    }

    fn __getnewargs__(&self) -> (i16, i16) {
        (self.x, self.y)
    }
}

#[pymethods]
impl Vector3int16 {
    #[new]
    #[pyo3(signature = (x = 0, y = 0, z = 0))]
    fn py_new(x: i16, y: i16, z: i16) -> Self {
        Self { x, y, z }
    }

    fn __repr__(&self) -> String {
        format!("Vector3int16(x={}, y={}, z={})", self.x, self.y, self.z)
    }

    fn __getnewargs__(&self) -> (i16, i16, i16) {
        (self.x, self.y, self.z)
    }
}

#[pymethods]
impl Color3 {
    #[new]
    #[pyo3(signature = (r = 0.0, g = 0.0, b = 0.0))]
    fn py_new(r: f32, g: f32, b: f32) -> Self {
        Self { r, g, b }
    }

    fn __repr__(&self) -> String {
        format!("Color3(r={:?}, g={:?}, b={:?})", self.r, self.g, self.b)
    }

    fn __getnewargs__(&self) -> (f32, f32, f32) {
        (self.r, self.g, self.b)
    }
}

#[pymethods]
impl Color3uint8 {
    #[new]
    #[pyo3(signature = (r = 0, g = 0, b = 0))]
    fn py_new(r: u8, g: u8, b: u8) -> Self {
        Self { r, g, b }
    }

    fn __repr__(&self) -> String {
        format!("Color3uint8(r={}, g={}, b={})", self.r, self.g, self.b)
    }

    fn __getnewargs__(&self) -> (u8, u8, u8) {
        (self.r, self.g, self.b)
    }
}

// GUI lengths, rays and rectangles

#[pymethods]
impl UDim {
    #[new]
    #[pyo3(signature = (scale = 0.0, offset = 0))]
    fn py_new(scale: f32, offset: i32) -> Self {
        Self { scale, offset }
    }

    fn __repr__(&self) -> String {
        format!("UDim(scale={:?}, offset={})", self.scale, self.offset)
    }

    fn __getnewargs__(&self) -> (f32, i32) {
        (self.scale, self.offset)
    }
}

#[pymethods]
impl UDim2 {
    #[new]
    #[pyo3(signature = (x = UDim::default(), y = UDim::default()))]
    fn py_new(x: UDim, y: UDim) -> Self {
        Self { x, y }
    }

    fn __repr__(&self) -> String {
        format!("UDim2(x={}, y={})", self.x.__repr__(), self.y.__repr__())
    }

    fn __getnewargs__(&self) -> (UDim, UDim) {
        (self.x, self.y)
    }
}

#[pymethods]
impl Ray {
    #[new]
    #[pyo3(signature = (origin = Vector3::default(), direction = Vector3::default()))]
    fn py_new(origin: Vector3, direction: Vector3) -> Self {
        Self { origin, direction }
    }

    fn __repr__(&self) -> String {
        format!(
            "Ray(origin={}, direction={})",
            self.origin.__repr__(),
            self.direction.__repr__()
        )
    }

    fn __getnewargs__(&self) -> (Vector3, Vector3) {
        (self.origin, self.direction)
    }
}

#[pymethods]
impl Rect {
    #[new]
    #[pyo3(signature = (min = Vector2::default(), max = Vector2::default()))]
    fn py_new(min: Vector2, max: Vector2) -> Self {
        Self { min, max }
    }

    fn __repr__(&self) -> String {
        format!(
            "Rect(min={}, max={})",
            self.min.__repr__(),
            self.max.__repr__()
        )
    }

    fn __getnewargs__(&self) -> (Vector2, Vector2) {
        (self.min, self.max)
    }
}

#[pymethods]
impl NumberRange {
    #[new]
    fn py_new(min: f32, max: f32) -> Self {
        Self { min, max }
    }

    fn __repr__(&self) -> String {
        format!("NumberRange(min={:?}, max={:?})", self.min, self.max)
    }

    fn __getnewargs__(&self) -> (f32, f32) {
        (self.min, self.max)
    }
}

// Sets of faces and axes

/// Whether bit `index` of `bits` is set
const fn bit(bits: u8, index: u8) -> bool {
    bits & (1 << index) != 0
}

#[pymethods]
impl Faces {
    #[new]
    #[pyo3(signature = (bits = 0))]
    fn py_new(bits: u8) -> Self {
        Self { bits }
    }

    /// Whether the set holds the right face, bit 0
    #[getter]
    fn right(&self) -> bool {
        bit(self.bits, 0)
    }

    /// Whether the set holds the top face, bit 1
    #[getter]
    fn top(&self) -> bool {
        bit(self.bits, 1)
    }

    /// Whether the set holds the back face, bit 2
    #[getter]
    fn back(&self) -> bool {
        bit(self.bits, 2)
    }

    /// Whether the set holds the left face, bit 3
    #[getter]
    fn left(&self) -> bool {
        bit(self.bits, 3)
    }

    /// Whether the set holds the bottom face, bit 4
    #[getter]
    fn bottom(&self) -> bool {
        bit(self.bits, 4)
    }

    /// Whether the set holds the front face, bit 5
    #[getter]
    fn front(&self) -> bool {
        bit(self.bits, 5)
    }

    fn __repr__(&self) -> String {
        format!("Faces(bits={:#08b})", self.bits)
    }

    fn __getnewargs__(&self) -> (u8,) {
        (self.bits,)
    }
}

#[pymethods]
impl Axes {
    #[new]
    #[pyo3(signature = (bits = 0))]
    fn py_new(bits: u8) -> Self {
        Self { bits }
    }

    /// Whether the set holds the X axis, bit 0
    #[getter]
    fn x(&self) -> bool {
        bit(self.bits, 0)
    }

    /// Whether the set holds the Y axis, bit 1
    #[getter]
    fn y(&self) -> bool {
        bit(self.bits, 1)
    }

    /// Whether the set holds the Z axis, bit 2
    #[getter]
    fn z(&self) -> bool {
        bit(self.bits, 2)
    }

    fn __repr__(&self) -> String {
        format!("Axes(bits={:#05b})", self.bits)
    }

    fn __getnewargs__(&self) -> (u8,) {
        (self.bits,)
    }
}

// Numbered values

#[pymethods]
impl BrickColor {
    #[new]
    fn py_new(number: u32) -> Self {
        Self { number }
    }

    fn __repr__(&self) -> String {
        format!("BrickColor(number={})", self.number)
    }

    fn __getnewargs__(&self) -> (u32,) {
        (self.number,)
    }
}

#[pymethods]
impl EnumValue {
    #[new]
    fn py_new(value: u32) -> Self {
        Self { value }
    }

    fn __repr__(&self) -> String {
        format!("EnumValue(value={})", self.value)
    }

    fn __getnewargs__(&self) -> (u32,) {
        (self.value,)
    }
}

#[pymethods]
impl SecurityCapabilities {
    #[new]
    #[pyo3(signature = (bits = 0))]
    fn py_new(bits: u64) -> Self {
        Self { bits }
    }

    fn __repr__(&self) -> String {
        format!("SecurityCapabilities(bits={:#x})", self.bits)
    }

    fn __getnewargs__(&self) -> (u64,) {
        (self.bits,)
    }
}

#[pymethods]
impl UniqueId {
    #[new]
    fn py_new(index: u32, time: u32, random: u64) -> Self {
        Self {
            index,
            time,
            random,
        }
    }

    fn __repr__(&self) -> String {
        format!(
            "UniqueId(index={}, time={}, random={:#x})",
            self.index, self.time, self.random
        )
    }

    fn __getnewargs__(&self) -> (u32, u32, u64) {
        (self.index, self.time, self.random)
    }

    /// An ID from the text `to_hex` gives, dashes allowed, or `None` when it
    /// is not 32 hexadecimal digits
    #[staticmethod]
    #[pyo3(name = "from_hex")]
    fn py_from_hex(text: &str) -> Option<Self> {
        Self::from_hex(text)
    }
}

// Frames

#[pymethods]
impl CFrame {
    #[new]
    #[pyo3(signature = (position = Vector3::default(), orientation = CFrame::IDENTITY))]
    fn py_new(position: Vector3, orientation: [[f32; 3]; 3]) -> Self {
        Self {
            position,
            orientation,
        }
    }

    /// A frame from the twelve numbers `components` gives
    #[staticmethod]
    #[pyo3(name = "from_components")]
    fn py_from_components(components: [f32; 12]) -> Self {
        Self::from_components(components)
    }

    fn __repr__(&self) -> String {
        format!(
            "CFrame(position={}, orientation={:?})",
            self.position.__repr__(),
            self.orientation
        )
    }

    fn __getnewargs__(&self) -> (Vector3, [[f32; 3]; 3]) {
        (self.position, self.orientation)
    }
}

// Sequences

#[pymethods]
impl NumberSequenceKeypoint {
    #[new]
    #[pyo3(signature = (time, value, envelope = 0.0))]
    fn py_new(time: f32, value: f32, envelope: f32) -> Self {
        Self {
            time,
            value,
            envelope,
        }
    }

    fn __repr__(&self) -> String {
        format!(
            "NumberSequenceKeypoint(time={:?}, value={:?}, envelope={:?})",
            self.time, self.value, self.envelope
        )
    }

    fn __getnewargs__(&self) -> (f32, f32, f32) {
        (self.time, self.value, self.envelope)
    }
}

#[pymethods]
impl NumberSequence {
    #[new]
    fn py_new(keypoints: Vec<NumberSequenceKeypoint>) -> Self {
        Self { keypoints }
    }

    fn __repr__(&self) -> String {
        let keypoints: Vec<String> = self
            .keypoints
            .iter()
            .map(NumberSequenceKeypoint::__repr__)
            .collect();
        format!("NumberSequence([{}])", keypoints.join(", "))
    }

    fn __getnewargs__(&self) -> (Vec<NumberSequenceKeypoint>,) {
        (self.keypoints.clone(),)
    }
}

#[pymethods]
impl ColorSequenceKeypoint {
    #[new]
    fn py_new(time: f32, color: Color3) -> Self {
        Self { time, color }
    }

    fn __repr__(&self) -> String {
        format!(
            "ColorSequenceKeypoint(time={:?}, color={})",
            self.time,
            self.color.__repr__()
        )
    }

    fn __getnewargs__(&self) -> (f32, Color3) {
        (self.time, self.color)
    }
}

#[pymethods]
impl ColorSequence {
    #[new]
    fn py_new(keypoints: Vec<ColorSequenceKeypoint>) -> Self {
        Self { keypoints }
    }

    fn __repr__(&self) -> String {
        let keypoints: Vec<String> = self
            .keypoints
            .iter()
            .map(ColorSequenceKeypoint::__repr__)
            .collect();
        format!("ColorSequence([{}])", keypoints.join(", "))
    }

    fn __getnewargs__(&self) -> (Vec<ColorSequenceKeypoint>,) {
        (self.keypoints.clone(),)
    }
}

// Fonts

#[pymethods]
impl Font {
    #[new]
    #[pyo3(signature = (family, weight = 400, style = 0, cached_face_id = String::new()))]
    fn py_new(family: String, weight: u16, style: u8, cached_face_id: String) -> Self {
        Self {
            family,
            weight,
            style,
            cached_face_id,
        }
    }

    fn __repr__(&self) -> String {
        format!(
            "Font(family={:?}, weight={}, style={}, cached_face_id={:?})",
            self.family, self.weight, self.style, self.cached_face_id
        )
    }

    fn __getnewargs__(&self) -> (String, u16, u8, String) {
        (
            self.family.clone(),
            self.weight,
            self.style,
            self.cached_face_id.clone(),
        )
    }
}

// Physical properties

#[pymethods]
impl CustomPhysicalProperties {
    #[new]
    #[pyo3(signature = (
        density,
        friction,
        elasticity,
        friction_weight = 1.0,
        elasticity_weight = 1.0,
        acoustic_absorption = None
    ))]
    fn py_new(
        density: f32,
        friction: f32,
        elasticity: f32,
        friction_weight: f32,
        elasticity_weight: f32,
        acoustic_absorption: Option<f32>,
    ) -> Self {
        Self {
            density,
            friction,
            elasticity,
            friction_weight,
            elasticity_weight,
            acoustic_absorption,
        }
    }

    fn __repr__(&self) -> String {
        format!(
            "CustomPhysicalProperties(density={:?}, friction={:?}, elasticity={:?}, \
             friction_weight={:?}, elasticity_weight={:?}, acoustic_absorption={})",
            self.density,
            self.friction,
            self.elasticity,
            self.friction_weight,
            self.elasticity_weight,
            self.acoustic_absorption
                .map_or_else(|| "None".to_owned(), |value| format!("{value:?}"))
        )
    }

    fn __getnewargs__(&self) -> (f32, f32, f32, f32, f32, Option<f32>) {
        (
            self.density,
            self.friction,
            self.elasticity,
            self.friction_weight,
            self.elasticity_weight,
            self.acoustic_absorption,
        )
    }
}

/// A part's physical properties: its material's own, or custom ones
#[pyclass(
    name = "PhysicalProperties",
    module = "libfleasion.rbx",
    frozen,
    eq,
    from_py_object
)]
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct PyPhysicalProperties(pub(crate) PhysicalProperties);

#[pymethods]
impl PyPhysicalProperties {
    /// The material's own properties, or `custom` ones. `acoustic_absorption`
    /// keeps the acoustic absorption bit some files set without custom
    /// properties
    #[new]
    #[pyo3(signature = (custom = None, *, acoustic_absorption = false))]
    fn py_new(
        custom: Option<CustomPhysicalProperties>,
        acoustic_absorption: bool,
    ) -> PyResult<Self> {
        let properties = match custom {
            None => PhysicalProperties::Default {
                acoustic_absorption,
            },
            Some(_) if acoustic_absorption => {
                return Err(PyValueError::new_err(
                    "custom properties hold their own acoustic absorption",
                ));
            }
            Some(custom) => PhysicalProperties::Custom(custom),
        };
        return Ok(Self(properties));
    }

    /// The custom properties, or `None` for the material's own
    #[getter]
    fn custom(&self) -> Option<CustomPhysicalProperties> {
        match self.0 {
            PhysicalProperties::Default { .. } => None,
            PhysicalProperties::Custom(custom) => Some(custom),
        }
    }

    /// Whether the acoustic absorption bit is set: for custom properties,
    /// whether they hold an acoustic absorption
    #[getter]
    fn acoustic_absorption(&self) -> bool {
        match self.0 {
            PhysicalProperties::Default {
                acoustic_absorption,
            } => acoustic_absorption,
            PhysicalProperties::Custom(custom) => custom.acoustic_absorption.is_some(),
        }
    }

    fn __repr__(&self) -> String {
        match self.0 {
            PhysicalProperties::Default {
                acoustic_absorption: false,
            } => "PhysicalProperties()".to_owned(),
            PhysicalProperties::Default {
                acoustic_absorption: true,
            } => "PhysicalProperties(acoustic_absorption=True)".to_owned(),
            PhysicalProperties::Custom(custom) => {
                format!("PhysicalProperties({})", custom.__repr__())
            }
        }
    }

    fn __getnewargs_ex__(
        &self,
    ) -> (
        (Option<CustomPhysicalProperties>,),
        HashMap<&'static str, bool>,
    ) {
        let flag = matches!(
            self.0,
            PhysicalProperties::Default {
                acoustic_absorption: true
            }
        );
        return (
            (self.custom(),),
            HashMap::from([("acoustic_absorption", flag)]),
        );
    }
}

// Content

/// What a Content property points at: nothing, an asset by URI, or an
/// instance
#[pyclass(
    name = "Content",
    module = "libfleasion.rbx",
    frozen,
    eq,
    from_py_object
)]
#[derive(Clone, Debug, PartialEq)]
pub struct PyContent(pub(crate) Content);

#[pymethods]
impl PyContent {
    /// Content pointing at nothing
    #[staticmethod]
    fn none() -> Self {
        Self(Content::None)
    }

    /// Content pointing at an asset or file by URI
    #[staticmethod]
    fn from_uri(uri: String) -> Self {
        Self(Content::Uri(uri))
    }

    /// Content pointing at an instance by referent: one in the same
    /// document, or with `external`, one outside it
    #[staticmethod]
    #[pyo3(signature = (referent, *, external = false))]
    fn from_object(referent: Option<Referent>, external: bool) -> Self {
        if external {
            return Self(Content::ExternalObject(referent));
        }
        return Self(Content::Object(referent));
    }

    /// Roblox's `ContentSourceType`: 0 for nothing, 1 for a URI and 2 for an
    /// instance. Other numbers are source types this does not know
    #[getter]
    fn source_type(&self) -> u32 {
        match self.0 {
            Content::None => 0,
            Content::Uri(_) => 1,
            Content::Object(_) | Content::ExternalObject(_) => 2,
            Content::Other(source_type) => source_type,
        }
    }

    /// The URI, if the content points at one
    #[getter]
    fn uri(&self) -> Option<&str> {
        match &self.0 {
            Content::Uri(uri) => Some(uri),
            _ => None,
        }
    }

    /// The instance's referent, if the content points at one
    #[getter]
    fn referent(&self) -> Option<Referent> {
        match self.0 {
            Content::Object(referent) | Content::ExternalObject(referent) => referent,
            _ => None,
        }
    }

    /// Whether the content points at an instance, in the document or
    /// outside it
    #[getter]
    fn is_object(&self) -> bool {
        matches!(self.0, Content::Object(_) | Content::ExternalObject(_))
    }

    /// Whether the instance pointed at is outside the document
    #[getter]
    fn external(&self) -> bool {
        matches!(self.0, Content::ExternalObject(_))
    }

    fn __repr__(&self) -> String {
        match &self.0 {
            Content::None => "Content.none()".to_owned(),
            Content::Uri(uri) => format!("Content.from_uri({uri:?})"),
            Content::Object(referent) | Content::ExternalObject(referent) => {
                let referent = referent.map_or_else(|| "None".to_owned(), |r| r.to_string());
                let external = if self.external() {
                    ", external=True"
                } else {
                    ""
                };
                format!("Content.from_object({referent}{external})")
            }
            Content::Other(source_type) => format!("<Content of source type {source_type}>"),
        }
    }
}
