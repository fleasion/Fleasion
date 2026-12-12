//! Rust enums of unit variants as real Python `enum.Enum` classes
//!
//! PyO3's own enums are classes of their own, so Python can't iterate one,
//! look a member up by name or value, or pickle one. Here each enum is
//! instead an `enum.Enum` subclass, made from the Rust enum's variants the
//! first time Python needs it. A Rust value converts to its member, the
//! same object every time, so `is` compares members; a member converts
//! back to its variant, and anything else, such as the member's name or
//! value, is refused.
//!
//! An enum implements [`PyEnum`], then `py_enum!` gives it its conversions
//! and the area's `#[pymodule_init]` adds the class with [`add`]:
//!
//! ```ignore
//! impl PyEnum for Rig {
//!     const NAME: &'static str = "Rig";
//!     const MODULE: &'static str = "libfleasion.animation";
//!     const DOC: &'static str = "The avatar rig an animation moves";
//!     const VARIANTS: &'static [Self] = &[Self::R6, Self::R15, Self::Unknown];
//!
//!     fn value(self) -> &'static str {
//!         self.name()
//!     }
//!
//!     fn class_cell() -> &'static PyOnceLock<EnumClass> {
//!         static CLASS: PyOnceLock<EnumClass> = PyOnceLock::new();
//!         &CLASS
//!     }
//! }
//! py_enum!(Rig);
//! ```

use std::fmt::Debug;

use pyo3::IntoPyObjectExt as _;
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyCFunction, PyDict, PyTuple, PyType};

/// A Rust enum of unit variants that Python sees as an `enum.Enum`
pub(crate) trait PyEnum: Copy + PartialEq + Debug + Send + Sync + 'static {
    /// The class's name
    const NAME: &'static str;
    /// The module the class belongs to, such as `libfleasion.animation`
    const MODULE: &'static str;
    /// The class's docstring
    const DOC: &'static str;
    /// Every variant, in the order Python lists the members
    const VARIANTS: &'static [Self];

    /// The member's name in Python: by default the variant's, in
    /// `SCREAMING_SNAKE_CASE`
    fn member_name(self) -> String {
        return screaming_snake(&format!("{self:?}"));
    }

    /// The member's value, which `str()` and f-strings also give
    fn value(self) -> &'static str;

    /// Adds properties, static methods and other class attributes to the
    /// class's namespace before the class is made. See [`add_property`]
    fn extend_class(_namespace: &Bound<'_, PyAny>) -> PyResult<()> {
        return Ok(());
    }

    /// Where the class is kept once made, a `static` of the implementing
    /// type's own
    fn class_cell() -> &'static PyOnceLock<EnumClass>;
}

/// An enum's class and its members, in [`PyEnum::VARIANTS`] order
pub(crate) struct EnumClass {
    class: Py<PyType>,
    members: Vec<Py<PyAny>>,
}

/// The enum's class, made on first use
fn class<E: PyEnum>(py: Python<'_>) -> PyResult<&'static EnumClass> {
    return E::class_cell().get_or_try_init(py, || make_class::<E>(py));
}

/// Makes the `enum.Enum` subclass for an enum
fn make_class<E: PyEnum>(py: Python<'_>) -> PyResult<EnumClass> {
    let module = py.import("enum")?;
    let base = module.getattr("Enum")?;
    let metaclass = module.getattr("EnumType")?;
    let bases = PyTuple::new(py, [&base])?;
    let namespace = metaclass.call_method1("__prepare__", (E::NAME, &bases))?;
    namespace.set_item("__module__", E::MODULE)?;
    namespace.set_item("__qualname__", E::NAME)?;
    namespace.set_item("__doc__", E::DOC)?;
    for &variant in E::VARIANTS {
        namespace.set_item(variant.member_name(), variant.value())?;
    }

    // str() gives the value rather than `Class.MEMBER`
    let value = py
        .import("operator")?
        .getattr("attrgetter")?
        .call1(("_value_",))?;
    let method = py
        .import("functools")?
        .getattr("partialmethod")?
        .call1((value,))?;
    namespace.set_item("__str__", method)?;
    E::extend_class(&namespace)?;

    let class = metaclass.call1((E::NAME, bases, namespace))?;
    let members = E::VARIANTS
        .iter()
        .map(|variant| Ok(class.getattr(variant.member_name())?.unbind()))
        .collect::<PyResult<_>>()?;
    return Ok(EnumClass {
        class: class.cast_into::<PyType>()?.unbind(),
        members,
    });
}

/// Adds the enum's class to an area's module
pub(crate) fn add<E: PyEnum>(module: &Bound<'_, PyModule>) -> PyResult<()> {
    let class = class::<E>(module.py())?;
    return module.add(E::NAME, class.class.bind(module.py()));
}

/// The member for a variant
pub(crate) fn member<'py, E: PyEnum>(py: Python<'py>, variant: E) -> PyResult<Bound<'py, PyAny>> {
    let index = E::VARIANTS
        .iter()
        .position(|known| *known == variant)
        .expect("every variant is listed in PyEnum::VARIANTS");
    return Ok(class::<E>(py)?.members[index].bind(py).clone());
}

/// The variant for a member, refusing anything but a member of the enum
pub(crate) fn variant<E: PyEnum>(object: Borrowed<'_, '_, PyAny>) -> PyResult<E> {
    let class = class::<E>(object.py())?;
    if let Some(index) = class.members.iter().position(|member| object.is(member)) {
        return Ok(E::VARIANTS[index]);
    }
    let given = object.get_type().qualname()?;
    return Err(PyTypeError::new_err(format!(
        "expected {}.{}, not {given}",
        E::MODULE,
        E::NAME
    )));
}

/// Adds a read-only property to an enum's class namespace, computed in Rust
/// from the member's variant
pub(crate) fn add_property<E, R>(
    namespace: &Bound<'_, PyAny>,
    name: &str,
    doc: &str,
    get: fn(E) -> R,
) -> PyResult<()>
where
    E: PyEnum,
    R: for<'py> IntoPyObject<'py> + 'static,
{
    let py = namespace.py();
    let getter = PyCFunction::new_closure(
        py,
        None,
        None,
        move |args: &Bound<'_, PyTuple>, _: Option<&Bound<'_, PyDict>>| -> PyResult<Py<PyAny>> {
            let variant: E = variant(args.get_item(0)?.as_borrowed())?;
            return get(variant).into_py_any(args.py());
        },
    )?;
    let property =
        py.import("builtins")?
            .getattr("property")?
            .call1((getter, py.None(), py.None(), doc))?;
    return namespace.set_item(name, property);
}

/// Adds a static method of one argument to an enum's class namespace,
/// computed in Rust
pub(crate) fn add_static_method<A, R>(
    namespace: &Bound<'_, PyAny>,
    name: &str,
    doc: &str,
    call: fn(A) -> R,
) -> PyResult<()>
where
    A: for<'a, 'py> FromPyObject<'a, 'py> + 'static,
    R: for<'py> IntoPyObject<'py> + 'static,
{
    let py = namespace.py();
    let function = PyCFunction::new_closure(
        py,
        None,
        None,
        move |args: &Bound<'_, PyTuple>, _: Option<&Bound<'_, PyDict>>| -> PyResult<Py<PyAny>> {
            let argument: A = args.get_item(0)?.extract().map_err(Into::into)?;
            return call(argument).into_py_any(args.py());
        },
    )?;
    let method = py
        .import("builtins")?
        .getattr("staticmethod")?
        .call1((function,))?;
    method.setattr("__doc__", doc)?;
    return namespace.set_item(name, method);
}

/// A name such as `TexturePack` or `Ktx2` as `TEXTURE_PACK` or `KTX2`
fn screaming_snake(name: &str) -> String {
    let mut out = String::with_capacity(name.len() + 4);
    let mut previous_lower = false;
    for character in name.chars() {
        if character.is_uppercase() && previous_lower {
            out.push('_');
        }
        previous_lower = character.is_lowercase() || character.is_ascii_digit();
        out.extend(character.to_uppercase());
    }
    return out;
}

/// Converts an enum to and from its members, through [`member`] and
/// [`variant`]
macro_rules! py_enum {
    ($enum:ty) => {
        impl<'a, 'py> ::pyo3::FromPyObject<'a, 'py> for $enum {
            type Error = ::pyo3::PyErr;

            fn extract(object: ::pyo3::Borrowed<'a, 'py, ::pyo3::PyAny>) -> ::pyo3::PyResult<Self> {
                $crate::python::enums::variant(object)
            }
        }

        impl<'py> ::pyo3::IntoPyObject<'py> for $enum {
            type Target = ::pyo3::PyAny;
            type Output = ::pyo3::Bound<'py, ::pyo3::PyAny>;
            type Error = ::pyo3::PyErr;

            fn into_pyobject(self, py: ::pyo3::Python<'py>) -> ::pyo3::PyResult<Self::Output> {
                $crate::python::enums::member(py, self)
            }
        }

        impl<'py> ::pyo3::IntoPyObject<'py> for &$enum {
            type Target = ::pyo3::PyAny;
            type Output = ::pyo3::Bound<'py, ::pyo3::PyAny>;
            type Error = ::pyo3::PyErr;

            fn into_pyobject(self, py: ::pyo3::Python<'py>) -> ::pyo3::PyResult<Self::Output> {
                $crate::python::enums::member(py, *self)
            }
        }
    };
}

pub(crate) use py_enum;

#[cfg(test)]
mod tests {
    use super::screaming_snake;

    #[test]
    fn variant_names_become_screaming_snake_case() {
        assert_eq!(screaming_snake("TexturePack"), "TEXTURE_PACK");
        assert_eq!(screaming_snake("Ktx2"), "KTX2");
        assert_eq!(screaming_snake("R15"), "R15");
        assert_eq!(screaming_snake("Mp3"), "MP3");
        assert_eq!(screaming_snake("Unknown"), "UNKNOWN");
    }
}
