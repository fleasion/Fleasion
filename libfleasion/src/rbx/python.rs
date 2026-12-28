//! The Python side of documents: a `Document` class owning the tree,
//! `Instance` handles into it, `Property` values as typed classes, and the
//! `libfleasion.rbx` module

use std::path::PathBuf;
use std::sync::{PoisonError, RwLock, RwLockReadGuard, RwLockWriteGuard};

use pyo3::create_exception;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::RwLockExt;
use pyo3::types::{PyBool, PyByteArray, PyBytes, PyDict, PyFloat, PyInt, PyString};

use super::variant::{
    Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint,
    CustomPhysicalProperties, EnumValue, Faces, Font, NumberRange, NumberSequence,
    NumberSequenceKeypoint, Ray, Rect, SecurityCapabilities, UDim, UDim2, UniqueId, Vector2,
    Vector2int16, Vector3, Vector3int16,
};
use super::{Format, Name, Referent, Variant, binary, xml};
use crate::asset::AssetKind;
use crate::python::PySource;

mod values;

use values::{PyContent, PyPhysicalProperties};

create_exception!(
    libfleasion.rbx,
    RbxError,
    PyValueError,
    "A Roblox document is malformed, or a change does not fit it."
);

impl From<super::RbxError> for PyErr {
    fn from(error: super::RbxError) -> Self {
        return match error {
            super::RbxError::File(error) => error.into(),
            error => RbxError::new_err(error.to_string()),
        };
    }
}

// Values to Python

/// A value as Python sees it: a `str`, `bytes`, `bool`, `int` or `float`
/// for the plain formats, a referent or `None` for a Ref, and a value class
/// for the rest
fn to_python<'py>(py: Python<'py>, value: &Variant) -> PyResult<Bound<'py, PyAny>> {
    let object = match value {
        Variant::String(text) => PyString::new(py, text).into_any(),
        Variant::BinaryString(bytes) | Variant::Bytecode(bytes) => {
            PyBytes::new(py, bytes).into_any()
        }
        Variant::SharedString(bytes) => PyBytes::new(py, bytes).into_any(),
        Variant::Bool(value) => PyBool::new(py, *value).to_owned().into_any(),
        Variant::Int32(value) => value.into_pyobject(py)?.into_any(),
        Variant::Int64(value) => value.into_pyobject(py)?.into_any(),
        Variant::Float32(value) => value.into_pyobject(py)?.into_any(),
        Variant::Float64(value) => value.into_pyobject(py)?.into_any(),
        Variant::Ref(referent) => referent.into_pyobject(py)?.into_any(),
        Variant::UDim(value) => Bound::new(py, *value)?.into_any(),
        Variant::UDim2(value) => Bound::new(py, *value)?.into_any(),
        Variant::Ray(value) => Bound::new(py, *value)?.into_any(),
        Variant::Faces(value) => Bound::new(py, *value)?.into_any(),
        Variant::Axes(value) => Bound::new(py, *value)?.into_any(),
        Variant::BrickColor(value) => Bound::new(py, *value)?.into_any(),
        Variant::Color3(value) => Bound::new(py, *value)?.into_any(),
        Variant::Color3uint8(value) => Bound::new(py, *value)?.into_any(),
        Variant::Vector2(value) => Bound::new(py, *value)?.into_any(),
        Variant::Vector3(value) => Bound::new(py, *value)?.into_any(),
        Variant::Vector2int16(value) => Bound::new(py, *value)?.into_any(),
        Variant::Vector3int16(value) => Bound::new(py, *value)?.into_any(),
        Variant::CFrame(value) => Bound::new(py, *value)?.into_any(),
        Variant::OptionalCFrame(value) => value.into_pyobject(py)?.into_any(),
        Variant::Enum(value) => Bound::new(py, *value)?.into_any(),
        Variant::NumberSequence(value) => Bound::new(py, value.clone())?.into_any(),
        Variant::ColorSequence(value) => Bound::new(py, value.clone())?.into_any(),
        Variant::NumberRange(value) => Bound::new(py, *value)?.into_any(),
        Variant::Rect(value) => Bound::new(py, *value)?.into_any(),
        Variant::PhysicalProperties(value) => {
            Bound::new(py, PyPhysicalProperties(*value))?.into_any()
        }
        Variant::UniqueId(value) => Bound::new(py, *value)?.into_any(),
        Variant::Font(value) => Bound::new(py, value.clone())?.into_any(),
        Variant::SecurityCapabilities(value) => Bound::new(py, *value)?.into_any(),
        Variant::Content(value) => Bound::new(py, PyContent(value.clone()))?.into_any(),
    };
    return Ok(object);
}

/// A value on its way to Python, converted as [`to_python`] does
pub(crate) struct PyValue(pub(crate) Variant);

impl<'py> IntoPyObject<'py> for PyValue {
    type Target = PyAny;
    type Output = Bound<'py, PyAny>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> PyResult<Self::Output> {
        to_python(py, &self.0)
    }
}

// Values from Python

/// Bytes from a `bytes` or `bytearray`, refusing a `str`
fn bytes_from(value: &Bound<'_, PyAny>) -> PyResult<Vec<u8>> {
    if let Ok(bytes) = value.cast::<PyBytes>() {
        return Ok(bytes.as_bytes().to_vec());
    }
    if let Ok(bytes) = value.cast::<PyByteArray>() {
        return Ok(bytes.to_vec());
    }
    let type_name = value.get_type().name()?;
    return Err(PyTypeError::new_err(format!(
        "expected bytes or bytearray, not {type_name}"
    )));
}

/// A value of `format`, which must be the Python type that format reads as
fn from_python_as(format: Format, value: &Bound<'_, PyAny>) -> PyResult<Variant> {
    let variant = match format {
        Format::String => Variant::String(value.extract()?),
        Format::BinaryString => Variant::BinaryString(bytes_from(value)?),
        Format::SharedString => Variant::SharedString(bytes_from(value)?.into()),
        Format::Bytecode => Variant::Bytecode(bytes_from(value)?),
        Format::Bool => Variant::Bool(value.extract()?),
        Format::Int32 => Variant::Int32(value.extract()?),
        Format::Int64 => Variant::Int64(value.extract()?),
        Format::Float32 => Variant::Float32(value.extract()?),
        Format::Float64 => Variant::Float64(value.extract()?),
        Format::Ref => Variant::Ref(value.extract()?),
        Format::UDim => Variant::UDim(value.extract()?),
        Format::UDim2 => Variant::UDim2(value.extract()?),
        Format::Ray => Variant::Ray(value.extract()?),
        Format::Faces => Variant::Faces(value.extract()?),
        Format::Axes => Variant::Axes(value.extract()?),
        Format::BrickColor => Variant::BrickColor(value.extract()?),
        Format::Color3 => Variant::Color3(value.extract()?),
        Format::Color3uint8 => Variant::Color3uint8(value.extract()?),
        Format::Vector2 => Variant::Vector2(value.extract()?),
        Format::Vector3 => Variant::Vector3(value.extract()?),
        Format::Vector2int16 => Variant::Vector2int16(value.extract()?),
        Format::Vector3int16 => Variant::Vector3int16(value.extract()?),
        Format::CFrame => Variant::CFrame(value.extract()?),
        Format::OptionalCFrame => Variant::OptionalCFrame(value.extract()?),
        Format::Enum => Variant::Enum(value.extract()?),
        Format::NumberSequence => Variant::NumberSequence(value.extract()?),
        Format::ColorSequence => Variant::ColorSequence(value.extract()?),
        Format::NumberRange => Variant::NumberRange(value.extract()?),
        Format::Rect => Variant::Rect(value.extract()?),
        Format::PhysicalProperties => {
            Variant::PhysicalProperties(value.extract::<PyPhysicalProperties>()?.0)
        }
        Format::UniqueId => Variant::UniqueId(value.extract()?),
        Format::Font => Variant::Font(value.extract()?),
        Format::SecurityCapabilities => Variant::SecurityCapabilities(value.extract()?),
        Format::Content => Variant::Content(value.extract::<PyContent>()?.0),
    };
    return Ok(variant);
}

/// The format a Python value reads as when none is given: `String` for a
/// `str`, `BinaryString` for bytes, `Int32` for an `int`, `Float32` for a
/// `float`, and the format of a value class. `None` is refused, as several
/// formats read as it
fn inferred_format(value: &Bound<'_, PyAny>) -> PyResult<Format> {
    if value.is_none() {
        return Err(PyTypeError::new_err(
            "None needs a format, such as Format.Ref or Format.OptionalCFrame",
        ));
    }

    // A bool is an int in Python, so it is checked first
    let format = if value.is_instance_of::<PyBool>() {
        Format::Bool
    } else if value.is_instance_of::<PyInt>() {
        Format::Int32
    } else if value.is_instance_of::<PyFloat>() {
        Format::Float32
    } else if value.is_instance_of::<PyString>() {
        Format::String
    } else if value.is_instance_of::<PyBytes>() || value.is_instance_of::<PyByteArray>() {
        Format::BinaryString
    } else {
        let classes = [
            (value.is_instance_of::<UDim>(), Format::UDim),
            (value.is_instance_of::<UDim2>(), Format::UDim2),
            (value.is_instance_of::<Ray>(), Format::Ray),
            (value.is_instance_of::<Faces>(), Format::Faces),
            (value.is_instance_of::<Axes>(), Format::Axes),
            (value.is_instance_of::<BrickColor>(), Format::BrickColor),
            (value.is_instance_of::<Color3>(), Format::Color3),
            (value.is_instance_of::<Color3uint8>(), Format::Color3uint8),
            (value.is_instance_of::<Vector2>(), Format::Vector2),
            (value.is_instance_of::<Vector3>(), Format::Vector3),
            (value.is_instance_of::<Vector2int16>(), Format::Vector2int16),
            (value.is_instance_of::<Vector3int16>(), Format::Vector3int16),
            (value.is_instance_of::<CFrame>(), Format::CFrame),
            (value.is_instance_of::<EnumValue>(), Format::Enum),
            (
                value.is_instance_of::<NumberSequence>(),
                Format::NumberSequence,
            ),
            (
                value.is_instance_of::<ColorSequence>(),
                Format::ColorSequence,
            ),
            (value.is_instance_of::<NumberRange>(), Format::NumberRange),
            (value.is_instance_of::<Rect>(), Format::Rect),
            (
                value.is_instance_of::<PyPhysicalProperties>(),
                Format::PhysicalProperties,
            ),
            (value.is_instance_of::<UniqueId>(), Format::UniqueId),
            (value.is_instance_of::<Font>(), Format::Font),
            (
                value.is_instance_of::<SecurityCapabilities>(),
                Format::SecurityCapabilities,
            ),
            (value.is_instance_of::<PyContent>(), Format::Content),
        ];
        let Some((_, format)) = classes.into_iter().find(|(matches, _)| *matches) else {
            let type_name = value.get_type().name()?;
            return Err(PyTypeError::new_err(format!(
                "a {type_name} is not a property value"
            )));
        };
        format
    };
    return Ok(format);
}

/// A value from Python, of `format` if given, or else of the format its
/// type reads as. A `Property` gives its own value, and its format must be
/// the one given
fn from_python(value: &Bound<'_, PyAny>, format: Option<Format>) -> PyResult<Variant> {
    if let Ok(property) = value.cast::<PyProperty>() {
        let variant = &property.get().variant;
        if let Some(format) = format
            && format != variant.format()
        {
            return Err(PyTypeError::new_err(format!(
                "the property is a {}, not a {}",
                variant.format().name(),
                format.name()
            )));
        }
        return Ok(variant.clone());
    }
    let format = match format {
        Some(format) => format,
        None => inferred_format(value)?,
    };
    return from_python_as(format, value);
}

// Classes

/// A property's value and its format
#[pyclass(name = "Property", module = "libfleasion.rbx", frozen, eq)]
#[derive(PartialEq)]
pub struct PyProperty {
    variant: Variant,
}

#[pymethods]
impl PyProperty {
    /// Pair a value with a format: the one given, or the one its type reads
    /// as. Fails if the value does not fit the format
    #[new]
    #[pyo3(signature = (value, *, format = None))]
    fn new(value: &Bound<'_, PyAny>, format: Option<Format>) -> PyResult<Self> {
        let variant = from_python(value, format)?;
        return Ok(Self { variant });
    }

    /// The value's format
    #[getter]
    fn format(&self) -> Format {
        self.variant.format()
    }

    /// The value, as a new Python object
    #[getter]
    fn value<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        to_python(py, &self.variant)
    }

    /// The value as text, as a properties panel shows it
    fn to_text(&self) -> String {
        self.variant.to_text()
    }

    /// The property edited to some text, in the same format
    fn edited(&self, text: &str) -> Self {
        Self {
            variant: self.variant.edited(text),
        }
    }

    /// The property carried over to another format
    fn convert(&self, format: Format) -> Self {
        Self {
            variant: self.variant.convert(format),
        }
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let value = to_python(py, &self.variant)?;
        return Ok(format!(
            "Property({}, format=Format.{})",
            value.repr()?,
            self.variant.format().name()
        ));
    }
}

fn property(value: &Variant) -> PyProperty {
    PyProperty {
        variant: value.clone(),
    }
}

/// A Roblox document: a tree of instances, read from and written to binary
/// or XML models and places
#[pyclass(name = "Document", module = "libfleasion.rbx", frozen)]
pub struct PyDocument {
    /// Locked rather than borrowed, so that a change waits for another
    /// thread to finish writing the document instead of failing. No Python
    /// code may run while a guard is held
    document: RwLock<super::Document>,
}

impl PyDocument {
    pub(crate) fn new(document: super::Document) -> Self {
        return Self {
            document: RwLock::new(document),
        };
    }

    /// The document to read, letting other Python threads run while waiting
    fn read_attached(&self, py: Python<'_>) -> RwLockReadGuard<'_, super::Document> {
        return self
            .document
            .read_py_attached(py)
            .unwrap_or_else(PoisonError::into_inner);
    }

    /// The document to change, letting other Python threads run while waiting
    fn write_attached(&self, py: Python<'_>) -> RwLockWriteGuard<'_, super::Document> {
        return self
            .document
            .write_py_attached(py)
            .unwrap_or_else(PoisonError::into_inner);
    }

    /// The document to read, for a caller without the GIL
    pub(crate) fn read_detached(&self) -> RwLockReadGuard<'_, super::Document> {
        return self.document.read().unwrap_or_else(PoisonError::into_inner);
    }

    /// The document to change, for a caller without the GIL
    pub(crate) fn write_detached(&self) -> RwLockWriteGuard<'_, super::Document> {
        return self
            .document
            .write()
            .unwrap_or_else(PoisonError::into_inner);
    }
}

/// An instance in a document, valid until it or an ancestor is destroyed
#[pyclass(name = "Instance", module = "libfleasion.rbx", frozen)]
pub struct PyInstance {
    document: Py<PyDocument>,
    referent: Referent,
}

fn handle(py: Python<'_>, document: &Py<PyDocument>, referent: Referent) -> PyInstance {
    PyInstance {
        document: document.clone_ref(py),
        referent,
    }
}

fn handles(
    py: Python<'_>,
    document: &Py<PyDocument>,
    referents: impl IntoIterator<Item = Referent>,
) -> Vec<PyInstance> {
    referents
        .into_iter()
        .map(|referent| handle(py, document, referent))
        .collect()
}

fn gone(referent: Referent) -> PyErr {
    RbxError::new_err(format!("instance {referent} is no longer in its document"))
}

#[pymethods]
impl PyDocument {
    /// An empty document
    #[new]
    fn py_new() -> Self {
        return Self::new(super::Document::new());
    }

    /// Read a binary or XML document, as Roblox delivers it, from data or a
    /// file, without the GIL
    #[staticmethod]
    fn read(py: Python<'_>, source: PySource) -> PyResult<Self> {
        let document = py.detach(|| super::decode(source.as_source()))?;
        return Ok(Self::new(document));
    }

    /// The document as a binary model or place, or `None` once written to
    /// `out`, without the GIL
    #[pyo3(signature = (*, out = None))]
    fn to_rbxm(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        return py.detach(|| {
            // The lock is let go before the file is written
            let data = binary::encode(&self.read_detached());
            return crate::python::output(data, out.as_deref());
        });
    }

    /// The document as an XML model or place, or `None` once written to
    /// `out`, without the GIL
    #[pyo3(signature = (*, out = None))]
    fn to_rbxmx(&self, py: Python<'_>, out: Option<PathBuf>) -> PyResult<Option<Vec<u8>>> {
        return py.detach(|| {
            // The lock is let go before the file is written
            let data = xml::encode(&self.read_detached());
            return crate::python::output(data, out.as_deref());
        });
    }

    fn __len__(&self, py: Python<'_>) -> usize {
        self.read_attached(py).len()
    }

    /// Whether the document is a place rather than a model: whether it
    /// holds a service or a DataModel
    #[getter]
    fn is_place(&self, py: Python<'_>) -> bool {
        self.read_attached(py).is_place()
    }

    /// The instances without a parent, in the order they were added
    #[getter]
    fn roots(slf: &Bound<'_, Self>) -> Vec<PyInstance> {
        let referents: Vec<Referent> = slf
            .get()
            .read_attached(slf.py())
            .roots()
            .map(super::Instance::referent)
            .collect();
        handles(slf.py(), &slf.clone().unbind(), referents)
    }

    /// Every instance, in the order they were added
    #[getter]
    fn instances(slf: &Bound<'_, Self>) -> Vec<PyInstance> {
        let referents: Vec<Referent> = slf
            .get()
            .read_attached(slf.py())
            .instances()
            .map(super::Instance::referent)
            .collect();
        handles(slf.py(), &slf.clone().unbind(), referents)
    }

    /// The instance with a referent, or `None`
    fn get(slf: &Bound<'_, Self>, referent: Referent) -> Option<PyInstance> {
        let exists = slf.get().read_attached(slf.py()).get(referent).is_some();
        exists.then(|| handle(slf.py(), &slf.clone().unbind(), referent))
    }

    /// The document's metadata, as a new dict
    #[getter]
    fn metadata<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let metadata = self.read_attached(py).metadata.clone();
        let dict = PyDict::new(py);
        for (key, value) in metadata {
            dict.set_item(key, value)?;
        }
        return Ok(dict);
    }

    #[setter]
    fn set_metadata(&self, py: Python<'_>, entries: Vec<(String, String)>) {
        self.write_attached(py).metadata = entries;
    }

    /// The distinct shared strings the document's properties hold
    #[getter]
    fn shared_strings(&self, py: Python<'_>) -> Vec<Vec<u8>> {
        py.detach(|| {
            let document = self.read_detached();
            let strings = document.shared_strings();
            strings.into_iter().map(<[u8]>::to_vec).collect()
        })
    }

    /// Copy the chunks and property payloads this does not decode from
    /// another document, as a rebuilt copy of it keeps them
    fn copy_unknown_data(slf: &Bound<'_, Self>, source: &Bound<'_, Self>) {
        if source.is(slf) {
            return;
        }
        // Copied first, as two threads each holding one document and waiting
        // for the other's would never finish
        let py = slf.py();
        let source = source.get().read_attached(py).clone();
        slf.get().write_attached(py).copy_unknown_data(&source);
    }

    /// Add an instance under `parent`, or as a root
    #[pyo3(signature = (class_name, *, parent = None))]
    fn create(
        slf: &Bound<'_, Self>,
        class_name: &str,
        parent: Option<&PyInstance>,
    ) -> PyResult<PyInstance> {
        let parent = match parent {
            Some(parent) if parent.document.as_ptr() != slf.as_ptr() => {
                return Err(RbxError::new_err("the parent is in another document"));
            }
            Some(parent) => Some(parent.referent),
            None => None,
        };
        let referent = slf
            .get()
            .write_attached(slf.py())
            .insert(class_name, parent)?;
        return Ok(handle(slf.py(), &slf.clone().unbind(), referent));
    }

    fn __repr__(&self, py: Python<'_>) -> String {
        format!("Document({} instances)", self.read_attached(py).len())
    }
}

impl PyInstance {
    /// Read the instance, failing if it has been destroyed
    fn with<T>(&self, py: Python<'_>, read: impl FnOnce(&super::Instance) -> T) -> PyResult<T> {
        let document = self.document.get().read_attached(py);
        let instance = document
            .get(self.referent)
            .ok_or_else(|| gone(self.referent))?;
        return Ok(read(instance));
    }

    /// Change the instance, failing if it has been destroyed
    fn with_mut<T>(
        &self,
        py: Python<'_>,
        change: impl FnOnce(&mut super::Instance) -> T,
    ) -> PyResult<T> {
        let mut document = self.document.get().write_attached(py);
        let instance = document
            .get_mut(self.referent)
            .ok_or_else(|| gone(self.referent))?;
        return Ok(change(instance));
    }
}

#[pymethods]
impl PyInstance {
    /// The document holding the instance
    #[getter]
    fn document(&self, py: Python<'_>) -> Py<PyDocument> {
        self.document.clone_ref(py)
    }

    /// The instance's ID in its document, which Ref values hold
    #[getter]
    fn referent(&self) -> Referent {
        self.referent
    }

    #[getter]
    fn get_class_name(&self, py: Python<'_>) -> PyResult<String> {
        self.with(py, |instance| instance.class_name.to_string())
    }

    #[setter]
    fn set_class_name(&self, py: Python<'_>, class_name: String) -> PyResult<()> {
        self.with_mut(py, |instance| instance.class_name = class_name.into())
    }

    #[getter]
    fn get_is_service(&self, py: Python<'_>) -> PyResult<bool> {
        self.with(py, |instance| instance.is_service)
    }

    #[setter]
    fn set_is_service(&self, py: Python<'_>, is_service: bool) -> PyResult<()> {
        self.with_mut(py, |instance| instance.is_service = is_service)
    }

    /// The instance's parent, or `None` for a root
    #[getter]
    fn get_parent(&self, py: Python<'_>) -> PyResult<Option<Self>> {
        let parent = self.with(py, super::Instance::parent)?;
        return Ok(parent.map(|referent| handle(py, &self.document, referent)));
    }

    /// Move the instance under another in the same document, after its
    /// children, or make it a root with `None`
    #[setter]
    fn set_parent(&self, py: Python<'_>, parent: Option<&Self>) -> PyResult<()> {
        let parent = match parent {
            Some(parent) if !parent.document.is(&self.document) => {
                return Err(RbxError::new_err("the parent is in another document"));
            }
            Some(parent) => Some(parent.referent),
            None => None,
        };
        self.document
            .get()
            .write_attached(py)
            .set_parent(self.referent, parent)?;
        return Ok(());
    }

    /// The instance's children, in order
    #[getter]
    fn children(&self, py: Python<'_>) -> PyResult<Vec<Self>> {
        let children = self.with(py, |instance| instance.children().to_vec())?;
        return Ok(handles(py, &self.document, children));
    }

    /// The instance's properties by name, as a new dict
    #[getter]
    fn properties<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let properties: Vec<(Name, PyProperty)> = self.with(py, |instance| {
            instance
                .properties
                .iter()
                .map(|(name, value)| (name.clone(), property(value)))
                .collect()
        })?;
        let dict = PyDict::new(py);
        for (name, property) in properties {
            dict.set_item(name.as_str(), property)?;
        }
        return Ok(dict);
    }

    /// One property, or `None` when the instance lacks it
    fn get_property(&self, py: Python<'_>, name: &str) -> PyResult<Option<PyProperty>> {
        self.with(py, |instance| instance.properties.get(name).map(property))
    }

    /// Set a property to a value: of `format` if given, or else of the
    /// format the value's type reads as. A `Property` sets its own value
    #[pyo3(signature = (name, value, *, format = None))]
    fn set_property(
        &self,
        py: Python<'_>,
        name: String,
        value: &Bound<'_, PyAny>,
        format: Option<Format>,
    ) -> PyResult<()> {
        let variant = from_python(value, format)?;
        self.with_mut(py, |instance| {
            instance.properties.insert(name, variant);
        })
    }

    /// Remove a property, returning whether the instance had it
    fn remove_property(&self, py: Python<'_>, name: &str) -> PyResult<bool> {
        self.with_mut(py, |instance| instance.properties.remove(name).is_some())
    }

    /// Remove the instance and its descendants from the document
    fn destroy(&self, py: Python<'_>) {
        self.document.get().write_attached(py).remove(self.referent);
    }

    fn __eq__(&self, other: &Self) -> bool {
        self.document.is(&other.document) && self.referent == other.referent
    }

    fn __hash__(&self) -> isize {
        (self.document.as_ptr() as isize)
            .wrapping_mul(31)
            .wrapping_add(self.referent as isize)
    }

    fn __repr__(&self, py: Python<'_>) -> String {
        let class_name = self.with(py, |instance| instance.class_name.clone());
        match class_name {
            Ok(class_name) => format!("Instance({class_name:?}, referent={})", self.referent),
            Err(_) => format!("Instance(destroyed, referent={})", self.referent),
        }
    }
}

/// A document written as `to`, one of the four document kinds of
/// `libfleasion.asset.AssetKind`, or `None` once written to `out`, without
/// the GIL. A payload already in that encoding is returned unwrapped but not
/// rewritten; a model can't be written as a place, nor a place as a model
#[pyfunction]
#[pyo3(signature = (source, to, *, out = None))]
fn convert(
    py: Python<'_>,
    source: PySource,
    to: AssetKind,
    out: Option<PathBuf>,
) -> PyResult<Option<Vec<u8>>> {
    py.detach(|| crate::python::output(super::convert(source.as_source(), to)?, out.as_deref()))
}

/// The data from its first `<roblox` marker, which starts both formats,
/// or from the XML declaration before it, or the data itself if it has no
/// valid document marker or is already recognized
#[pyfunction]
fn strip_prefix(data: &[u8]) -> &[u8] {
    super::strip_prefix(data)
}

/// Roblox documents: binary and XML models and places
#[pymodule(submodule, module = "libfleasion")]
pub mod rbx {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{
        Axes, BrickColor, CFrame, Color3, Color3uint8, ColorSequence, ColorSequenceKeypoint,
        CustomPhysicalProperties, EnumValue, Faces, Font, NumberRange, NumberSequence,
        NumberSequenceKeypoint, PyContent, PyDocument, PyInstance, PyPhysicalProperties,
        PyProperty, Ray, Rect, SecurityCapabilities, UDim, UDim2, UniqueId, Vector2, Vector2int16,
        Vector3, Vector3int16, convert, strip_prefix,
    };

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add("RbxError", py.get_type::<super::RbxError>())?;
        crate::python::enums::add::<crate::rbx::Format>(module)?;
        return Ok(());
    }
}
