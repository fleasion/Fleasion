//! The Python side of documents: a `Document` class owning the tree,
//! `Instance` handles into it, `Property` values in plain Python shapes, and
//! the `libfleasion.rbx` module

use pyo3::create_exception;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

use super::variant::{
    CFrame, Color3, ColorSequenceKeypoint, Content, CustomPhysicalProperties, Font,
    NumberSequenceKeypoint, PhysicalProperties, UDim, UniqueId, Vector2, Vector3,
};
use super::{Format, Referent, Variant, binary, xml};

create_exception!(
    libfleasion.rbx,
    RbxError,
    PyValueError,
    "A Roblox document is malformed, or a change does not fit it."
);

impl From<super::RbxError> for PyErr {
    fn from(error: super::RbxError) -> Self {
        RbxError::new_err(error.to_string())
    }
}

// Values to Python

fn vector3_dict<'py>(py: Python<'py>, vector: Vector3) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("X", vector.x)?;
    dict.set_item("Y", vector.y)?;
    dict.set_item("Z", vector.z)?;
    return Ok(dict);
}

fn vector2_dict<'py>(py: Python<'py>, vector: Vector2) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("X", vector.x)?;
    dict.set_item("Y", vector.y)?;
    return Ok(dict);
}

fn cframe_dict<'py>(py: Python<'py>, cframe: &CFrame) -> PyResult<Bound<'py, PyDict>> {
    let dict = vector3_dict(py, cframe.position)?;
    for (row, values) in cframe.orientation.iter().enumerate() {
        for (column, value) in values.iter().enumerate() {
            dict.set_item(format!("R{row}{column}"), value)?;
        }
    }
    return Ok(dict);
}

fn color3_dict<'py>(py: Python<'py>, color: Color3) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("R", color.r)?;
    dict.set_item("G", color.g)?;
    dict.set_item("B", color.b)?;
    return Ok(dict);
}

/// A value as Python sees it: numbers, strings, bytes, `None`, or dicts and
/// lists of them
fn to_python<'py>(py: Python<'py>, value: &Variant) -> PyResult<Bound<'py, PyAny>> {
    let object = match value {
        Variant::String(text) => PyString::new(py, text).into_any(),
        Variant::BinaryString(bytes) | Variant::SharedString(bytes) | Variant::Bytecode(bytes) => {
            PyBytes::new(py, bytes).into_any()
        }
        Variant::Bool(value) => value.into_pyobject(py)?.to_owned().into_any(),
        Variant::Int32(value) => value.into_pyobject(py)?.into_any(),
        Variant::Float32(value) => value.into_pyobject(py)?.into_any(),
        Variant::Float64(value) => value.into_pyobject(py)?.into_any(),
        Variant::Faces(mask) | Variant::Axes(mask) => mask.into_pyobject(py)?.into_any(),
        Variant::BrickColor(value) | Variant::Enum(value) => value.into_pyobject(py)?.into_any(),
        Variant::Int64(value) => value.into_pyobject(py)?.into_any(),
        Variant::SecurityCapabilities(value) => value.into_pyobject(py)?.into_any(),
        Variant::Ref(referent) => referent.into_pyobject(py)?.into_any(),
        Variant::UDim(udim) => {
            let dict = PyDict::new(py);
            dict.set_item("S", udim.scale)?;
            dict.set_item("O", udim.offset)?;
            dict.into_any()
        }
        Variant::UDim2(x, y) => {
            let dict = PyDict::new(py);
            dict.set_item("XS", x.scale)?;
            dict.set_item("XO", x.offset)?;
            dict.set_item("YS", y.scale)?;
            dict.set_item("YO", y.offset)?;
            dict.into_any()
        }
        Variant::Ray { origin, direction } => {
            let dict = PyDict::new(py);
            dict.set_item("origin", vector3_dict(py, *origin)?)?;
            dict.set_item("direction", vector3_dict(py, *direction)?)?;
            dict.into_any()
        }
        Variant::Color3(color) => color3_dict(py, *color)?.into_any(),
        Variant::Color3uint8([r, g, b]) => {
            let dict = PyDict::new(py);
            dict.set_item("R", r)?;
            dict.set_item("G", g)?;
            dict.set_item("B", b)?;
            dict.into_any()
        }
        Variant::Vector2(vector) => vector2_dict(py, *vector)?.into_any(),
        Variant::Vector3(vector) => vector3_dict(py, *vector)?.into_any(),
        Variant::Vector2int16([x, y]) => {
            let dict = PyDict::new(py);
            dict.set_item("X", x)?;
            dict.set_item("Y", y)?;
            dict.into_any()
        }
        Variant::Vector3int16([x, y, z]) => {
            let dict = PyDict::new(py);
            dict.set_item("X", x)?;
            dict.set_item("Y", y)?;
            dict.set_item("Z", z)?;
            dict.into_any()
        }
        Variant::CFrame(cframe) => cframe_dict(py, cframe)?.into_any(),
        Variant::OptionalCFrame(cframe) => match cframe {
            Some(cframe) => cframe_dict(py, cframe)?.into_any(),
            None => py.None().into_bound(py),
        },
        Variant::NumberSequence(keypoints) => {
            let list = PyList::empty(py);
            for keypoint in keypoints {
                let dict = PyDict::new(py);
                dict.set_item("Time", keypoint.time)?;
                dict.set_item("Value", keypoint.value)?;
                dict.set_item("Envelope", keypoint.envelope)?;
                list.append(dict)?;
            }
            list.into_any()
        }
        Variant::ColorSequence(keypoints) => {
            let list = PyList::empty(py);
            for keypoint in keypoints {
                let dict = color3_dict(py, keypoint.color)?;
                dict.set_item("Time", keypoint.time)?;
                list.append(dict)?;
            }
            list.into_any()
        }
        Variant::NumberRange { min, max } => {
            let dict = PyDict::new(py);
            dict.set_item("Min", min)?;
            dict.set_item("Max", max)?;
            dict.into_any()
        }
        Variant::Rect { min, max } => {
            let dict = PyDict::new(py);
            dict.set_item("min", vector2_dict(py, *min)?)?;
            dict.set_item("max", vector2_dict(py, *max)?)?;
            dict.into_any()
        }
        Variant::PhysicalProperties(properties) => match properties {
            PhysicalProperties::Default {
                acoustic_absorption: false,
            } => py.None().into_bound(py),
            PhysicalProperties::Default {
                acoustic_absorption: true,
            } => {
                let dict = PyDict::new(py);
                dict.set_item("CustomPhysics", false)?;
                dict.set_item("HasAcousticAbsorption", true)?;
                dict.into_any()
            }
            PhysicalProperties::Custom(custom) => {
                let dict = PyDict::new(py);
                dict.set_item("CustomPhysics", true)?;
                dict.set_item("Density", custom.density)?;
                dict.set_item("Friction", custom.friction)?;
                dict.set_item("Elasticity", custom.elasticity)?;
                dict.set_item("FrictionWeight", custom.friction_weight)?;
                dict.set_item("ElasticityWeight", custom.elasticity_weight)?;
                if let Some(absorption) = custom.acoustic_absorption {
                    dict.set_item("AcousticAbsorption", absorption)?;
                }
                dict.into_any()
            }
        },
        Variant::UniqueId(id) => {
            let dict = PyDict::new(py);
            dict.set_item("Index", id.index)?;
            dict.set_item("Time", id.time)?;
            dict.set_item("Random", id.random)?;
            dict.into_any()
        }
        Variant::Font(font) => {
            let dict = PyDict::new(py);
            dict.set_item("Family", &font.family)?;
            dict.set_item("Weight", font.weight)?;
            dict.set_item("Style", font.style)?;
            dict.set_item("CachedFaceId", &font.cached_face_id)?;
            dict.into_any()
        }
        Variant::Content(content) => match content {
            Content::None => py.None().into_bound(py),
            Content::Uri(uri) => {
                let dict = PyDict::new(py);
                dict.set_item("SourceType", "Uri")?;
                dict.set_item("Uri", uri)?;
                dict.into_any()
            }
            Content::Object(referent) | Content::ExternalObject(referent) => {
                let dict = PyDict::new(py);
                dict.set_item("SourceType", "Object")?;
                dict.set_item("Ref", referent)?;
                if matches!(content, Content::ExternalObject(_)) {
                    dict.set_item("External", true)?;
                }
                dict.into_any()
            }
            Content::Other(source_type) => {
                let dict = PyDict::new(py);
                dict.set_item("SourceType", source_type)?;
                dict.into_any()
            }
        },
    };
    return Ok(object);
}

// Values from Python

/// A field of a value dict, or `None` when absent
fn field<'py>(value: &Bound<'py, PyAny>, key: &str) -> PyResult<Option<Bound<'py, PyAny>>> {
    let Ok(dict) = value.cast::<PyDict>() else {
        let type_name = value.get_type().name()?;
        return Err(PyTypeError::new_err(format!(
            "expected a dict, not {type_name}"
        )));
    };
    return dict.get_item(key);
}

/// A field extracted to `T`, or `default` when absent
fn get<'py, T>(value: &Bound<'py, PyAny>, key: &str, default: T) -> PyResult<T>
where
    T: for<'a> FromPyObject<'a, 'py, Error = PyErr>,
{
    match field(value, key)? {
        Some(item) => item.extract(),
        None => Ok(default),
    }
}

/// A float field, accepting ints, stored as float32
fn float(value: &Bound<'_, PyAny>, key: &str, default: f32) -> PyResult<f32> {
    Ok(get::<f64>(value, key, f64::from(default))? as f32)
}

fn vector3_from(value: &Bound<'_, PyAny>) -> PyResult<Vector3> {
    Ok(Vector3 {
        x: float(value, "X", 0.0)?,
        y: float(value, "Y", 0.0)?,
        z: float(value, "Z", 0.0)?,
    })
}

fn vector2_from(value: &Bound<'_, PyAny>) -> PyResult<Vector2> {
    Ok(Vector2 {
        x: float(value, "X", 0.0)?,
        y: float(value, "Y", 0.0)?,
    })
}

fn color3_from(value: &Bound<'_, PyAny>) -> PyResult<Color3> {
    Ok(Color3 {
        r: float(value, "R", 0.0)?,
        g: float(value, "G", 0.0)?,
        b: float(value, "B", 0.0)?,
    })
}

fn cframe_from(value: &Bound<'_, PyAny>) -> PyResult<CFrame> {
    let mut cframe = CFrame {
        position: vector3_from(value)?,
        orientation: CFrame::IDENTITY,
    };
    for (row, values) in cframe.orientation.iter_mut().enumerate() {
        for (column, entry) in values.iter_mut().enumerate() {
            *entry = float(value, &format!("R{row}{column}"), *entry)?;
        }
    }
    return Ok(cframe);
}

/// Bytes from `bytes`, or the UTF-8 of a `str`
fn bytes_from(value: &Bound<'_, PyAny>) -> PyResult<Vec<u8>> {
    if let Ok(text) = value.cast::<PyString>() {
        return Ok(text.to_str()?.as_bytes().to_vec());
    }
    return value.extract::<Vec<u8>>();
}

/// A value of `format` from its Python shape
fn from_python(format: Format, value: &Bound<'_, PyAny>) -> PyResult<Variant> {
    let variant = match format {
        Format::String => {
            if let Ok(bytes) = value.cast::<PyBytes>() {
                // Text in a bytes object stays text; anything else is binary
                match std::str::from_utf8(bytes.as_bytes()) {
                    Ok(text) => Variant::String(text.to_owned()),
                    Err(_) => Variant::BinaryString(bytes.as_bytes().to_vec()),
                }
            } else {
                Variant::String(value.extract()?)
            }
        }
        Format::BinaryString => Variant::BinaryString(bytes_from(value)?),
        Format::SharedString => Variant::SharedString(bytes_from(value)?),
        Format::Bytecode => Variant::Bytecode(bytes_from(value)?),
        Format::Bool => Variant::Bool(value.is_truthy()?),
        Format::Int32 => Variant::Int32(value.extract()?),
        Format::Float32 => Variant::Float32(value.extract::<f64>()? as f32),
        Format::Float64 => Variant::Float64(value.extract()?),
        Format::Faces => Variant::Faces(value.extract()?),
        Format::Axes => Variant::Axes(value.extract()?),
        Format::BrickColor => Variant::BrickColor(value.extract()?),
        Format::Enum => Variant::Enum(value.extract()?),
        Format::Int64 => Variant::Int64(value.extract()?),
        Format::SecurityCapabilities => Variant::SecurityCapabilities(value.extract()?),
        Format::Ref => Variant::Ref(value.extract::<Option<Referent>>()?),
        Format::UDim => Variant::UDim(UDim {
            scale: float(value, "S", 0.0)?,
            offset: get(value, "O", 0)?,
        }),
        Format::UDim2 => Variant::UDim2(
            UDim {
                scale: float(value, "XS", 0.0)?,
                offset: get(value, "XO", 0)?,
            },
            UDim {
                scale: float(value, "YS", 0.0)?,
                offset: get(value, "YO", 0)?,
            },
        ),
        Format::Ray => {
            let part = |key: &str| -> PyResult<Vector3> {
                field(value, key)?.map_or(Ok(Vector3::default()), |item| vector3_from(&item))
            };
            Variant::Ray {
                origin: part("origin")?,
                direction: part("direction")?,
            }
        }
        Format::Color3 => Variant::Color3(color3_from(value)?),
        Format::Color3uint8 => Variant::Color3uint8([
            get(value, "R", 0)?,
            get(value, "G", 0)?,
            get(value, "B", 0)?,
        ]),
        Format::Vector2 => Variant::Vector2(vector2_from(value)?),
        Format::Vector3 => Variant::Vector3(vector3_from(value)?),
        Format::Vector2int16 => Variant::Vector2int16([get(value, "X", 0)?, get(value, "Y", 0)?]),
        Format::Vector3int16 => Variant::Vector3int16([
            get(value, "X", 0)?,
            get(value, "Y", 0)?,
            get(value, "Z", 0)?,
        ]),
        Format::CFrame => Variant::CFrame(cframe_from(value)?),
        Format::OptionalCFrame => Variant::OptionalCFrame(if value.is_none() {
            None
        } else {
            Some(cframe_from(value)?)
        }),
        Format::NumberSequence => Variant::NumberSequence(
            value
                .try_iter()?
                .map(|item| {
                    let item = item?;
                    Ok(NumberSequenceKeypoint {
                        time: float(&item, "Time", 0.0)?,
                        value: float(&item, "Value", 0.0)?,
                        envelope: float(&item, "Envelope", 0.0)?,
                    })
                })
                .collect::<PyResult<_>>()?,
        ),
        Format::ColorSequence => Variant::ColorSequence(
            value
                .try_iter()?
                .map(|item| {
                    let item = item?;
                    Ok(ColorSequenceKeypoint {
                        time: float(&item, "Time", 0.0)?,
                        color: color3_from(&item)?,
                    })
                })
                .collect::<PyResult<_>>()?,
        ),
        Format::NumberRange => Variant::NumberRange {
            min: float(value, "Min", 0.0)?,
            max: float(value, "Max", 0.0)?,
        },
        Format::Rect => {
            let part = |key: &str| -> PyResult<Vector2> {
                field(value, key)?.map_or(Ok(Vector2::default()), |item| vector2_from(&item))
            };
            Variant::Rect {
                min: part("min")?,
                max: part("max")?,
            }
        }
        Format::PhysicalProperties => Variant::PhysicalProperties(if value.is_none() {
            PhysicalProperties::Default {
                acoustic_absorption: false,
            }
        } else if !get(value, "CustomPhysics", true)? {
            PhysicalProperties::Default {
                acoustic_absorption: get(value, "HasAcousticAbsorption", false)?,
            }
        } else {
            let absorption = field(value, "AcousticAbsorption")?
                .map(|item| item.extract::<f64>().map(|wide| wide as f32))
                .transpose()?;
            PhysicalProperties::Custom(CustomPhysicalProperties {
                density: float(value, "Density", 0.0)?,
                friction: float(value, "Friction", 0.0)?,
                elasticity: float(value, "Elasticity", 0.0)?,
                friction_weight: float(value, "FrictionWeight", 0.0)?,
                elasticity_weight: float(value, "ElasticityWeight", 0.0)?,
                acoustic_absorption: absorption,
            })
        }),
        Format::UniqueId => Variant::UniqueId(UniqueId {
            index: get(value, "Index", 0)?,
            time: get(value, "Time", 0)?,
            random: get(value, "Random", 0)?,
        }),
        Format::Font => {
            let style = match field(value, "Style")? {
                Some(style) if style.is_instance_of::<PyString>() => {
                    match style.extract::<String>()?.as_str() {
                        "Italic" => 1,
                        _ => 0,
                    }
                }
                Some(style) => style.extract()?,
                None => 0,
            };
            Variant::Font(Font {
                family: get(value, "Family", String::new())?,
                weight: get(value, "Weight", 400)?,
                style,
                cached_face_id: get(value, "CachedFaceId", String::new())?,
            })
        }
        Format::Content => Variant::Content(content_from(value)?),
    };
    return Ok(variant);
}

fn content_from(value: &Bound<'_, PyAny>) -> PyResult<Content> {
    if value.is_none() {
        return Ok(Content::None);
    }
    if let Ok(text) = value.cast::<PyString>() {
        let text = text.to_str()?;
        return Ok(if text.is_empty() {
            Content::None
        } else {
            Content::Uri(text.to_owned())
        });
    }
    let source = field(value, "SourceType")?;
    if let Some(source) = &source
        && source.is_instance_of::<PyString>()
    {
        return Ok(match source.extract::<String>()?.as_str() {
            "Uri" => Content::Uri(get(value, "Uri", String::new())?),
            "Object" => {
                let referent = get::<Option<Referent>>(value, "Ref", None)?;
                if get(value, "External", false)? {
                    Content::ExternalObject(referent)
                } else {
                    Content::Object(referent)
                }
            }
            _ => Content::None,
        });
    }
    return Ok(match source {
        Some(source) => match source.extract::<u32>()? {
            0 => Content::None,
            other => Content::Other(other),
        },
        None => Content::None,
    });
}

// Formats as names

impl<'a, 'py> FromPyObject<'a, 'py> for Format {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        let name: &str = obj.extract()?;
        return Ok(name.parse()?);
    }
}

impl<'py> IntoPyObject<'py> for Format {
    type Target = PyString;
    type Output = Bound<'py, PyString>;
    type Error = std::convert::Infallible;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        Ok(PyString::intern(py, self.name()))
    }
}

// Classes

/// A property's value and its format
#[pyclass(name = "Property", module = "libfleasion.rbx", frozen)]
pub struct PyProperty {
    #[pyo3(get)]
    format: Format,
    #[pyo3(get)]
    value: Py<PyAny>,
}

#[pymethods]
impl PyProperty {
    #[new]
    fn new(py: Python<'_>, format_name: Format, value: Py<PyAny>) -> PyResult<Self> {
        // Check the value fits the format now rather than on writing
        from_python(format_name, value.bind(py))?;
        return Ok(Self {
            format: format_name,
            value,
        });
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        Ok(format!(
            "Property({:?}, {})",
            self.format.name(),
            self.value.bind(py).repr()?
        ))
    }
}

fn property(py: Python<'_>, value: &Variant) -> PyResult<PyProperty> {
    Ok(PyProperty {
        format: value.format(),
        value: to_python(py, value)?.unbind(),
    })
}

/// A Roblox document: a tree of instances, read from and written to binary
/// or XML models and places
#[pyclass(name = "Document", module = "libfleasion.rbx")]
pub struct PyDocument {
    pub(crate) document: super::Document,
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
    fn new() -> Self {
        Self {
            document: super::Document::new(),
        }
    }

    /// Read a binary or XML document, gzip-wrapped or not, without the GIL
    #[staticmethod]
    fn read(py: Python<'_>, data: &[u8]) -> PyResult<Self> {
        let document = py.detach(|| super::decode(data))?;
        return Ok(Self { document });
    }

    /// The document as a binary model or place, without the GIL
    fn to_rbxm(&self, py: Python<'_>) -> Vec<u8> {
        let document = &self.document;
        py.detach(|| binary::encode(document))
    }

    /// The document as an XML model or place, without the GIL
    fn to_rbxmx(&self, py: Python<'_>) -> Vec<u8> {
        let document = &self.document;
        py.detach(|| xml::encode(document))
    }

    fn __len__(&self) -> usize {
        self.document.len()
    }

    /// The instances without a parent, in the order they were added
    #[getter]
    fn roots(slf: &Bound<'_, Self>) -> Vec<PyInstance> {
        let referents: Vec<Referent> = slf
            .borrow()
            .document
            .roots()
            .map(super::Instance::referent)
            .collect();
        handles(slf.py(), &slf.clone().unbind(), referents)
    }

    /// Every instance, in the order they were added
    #[getter]
    fn instances(slf: &Bound<'_, Self>) -> Vec<PyInstance> {
        let referents: Vec<Referent> = slf
            .borrow()
            .document
            .instances()
            .map(super::Instance::referent)
            .collect();
        handles(slf.py(), &slf.clone().unbind(), referents)
    }

    /// The instance with a referent, or `None`
    fn get(slf: &Bound<'_, Self>, referent: Referent) -> Option<PyInstance> {
        let exists = slf.borrow().document.get(referent).is_some();
        exists.then(|| handle(slf.py(), &slf.clone().unbind(), referent))
    }

    /// The document's metadata, as a new dict
    #[getter]
    fn metadata<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        for (key, value) in &self.document.metadata {
            dict.set_item(key, value)?;
        }
        return Ok(dict);
    }

    #[setter]
    fn set_metadata(&mut self, entries: Vec<(String, String)>) {
        self.document.metadata = entries;
    }

    /// The distinct shared strings the document's properties hold
    #[getter]
    fn shared_strings(&self) -> Vec<Vec<u8>> {
        let mut strings: Vec<Vec<u8>> = Vec::new();
        for instance in self.document.instances() {
            for value in instance.properties.values() {
                if let Variant::SharedString(bytes) = value
                    && !strings.contains(bytes)
                {
                    strings.push(bytes.clone());
                }
            }
        }
        return strings;
    }

    /// Copy the chunks and property payloads this does not decode from
    /// another document, as a rebuilt copy of it keeps them
    fn copy_unknown_data(slf: &Bound<'_, Self>, source: &Bound<'_, Self>) {
        if source.is(slf) {
            return;
        }
        let source = source.borrow();
        let mut target = slf.borrow_mut();
        target
            .document
            .raw_chunks
            .clone_from(&source.document.raw_chunks);
        target
            .document
            .raw_properties
            .clone_from(&source.document.raw_properties);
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
        let referent = slf.borrow_mut().document.insert(class_name, parent)?;
        return Ok(handle(slf.py(), &slf.clone().unbind(), referent));
    }

    fn __repr__(&self) -> String {
        format!("Document({} instances)", self.document.len())
    }
}

impl PyInstance {
    /// Read the instance, failing if it has been destroyed
    fn with<T>(&self, py: Python<'_>, read: impl FnOnce(&super::Instance) -> T) -> PyResult<T> {
        let document = self.document.borrow(py);
        let instance = document
            .document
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
        let mut document = self.document.borrow_mut(py);
        let instance = document
            .document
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
        self.with(py, |instance| instance.class_name.clone())
    }

    #[setter]
    fn set_class_name(&self, py: Python<'_>, class_name: String) -> PyResult<()> {
        self.with_mut(py, |instance| instance.class_name = class_name)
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
            .borrow_mut(py)
            .document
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
        let document = self.document.borrow(py);
        let instance = document
            .document
            .get(self.referent)
            .ok_or_else(|| gone(self.referent))?;
        let dict = PyDict::new(py);
        for (name, value) in &instance.properties {
            dict.set_item(name, property(py, value)?)?;
        }
        return Ok(dict);
    }

    /// One property, or `None` when the instance lacks it
    fn get_property(&self, py: Python<'_>, name: &str) -> PyResult<Option<PyProperty>> {
        let document = self.document.borrow(py);
        let instance = document
            .document
            .get(self.referent)
            .ok_or_else(|| gone(self.referent))?;
        return instance
            .properties
            .get(name)
            .map(|value| property(py, value))
            .transpose();
    }

    /// Set a property to a value of a format
    fn set_property(
        &self,
        py: Python<'_>,
        name: String,
        format_name: Format,
        value: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let variant = from_python(format_name, value)?;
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
        self.document.borrow_mut(py).document.remove(self.referent);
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

/// What kind of Roblox document some data is: `'rbxm'`, `'rbxmx'`, `'rbxl'`
/// for a place, or `None`, without the GIL
#[pyfunction]
fn classify(py: Python<'_>, data: &[u8]) -> Option<&'static str> {
    py.detach(|| super::classify(data).map(super::DocumentKind::name))
}

/// Roblox documents: binary and XML models and places
#[pymodule(submodule, module = "libfleasion")]
pub mod rbx {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::{PyDocument, PyInstance, PyProperty, classify};

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let py = module.py();
        module.add("RbxError", py.get_type::<super::RbxError>())?;
        let formats: Vec<&str> = crate::rbx::Format::ALL
            .iter()
            .map(|format| format.name())
            .collect();
        module.add("FORMATS", formats)?;
        return Ok(());
    }
}
