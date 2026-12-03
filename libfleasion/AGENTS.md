# libfleasion

Fleasion's Rust code: one crate, built by maturin into the Python package `libfleasion`. It is a uv workspace member of the Fleasion repo, so `uv sync` or `uv run` at the root builds and installs it, and rebuilds it when a file in `[tool.uv] cache-keys` changes.

## Layout

- One crate. Each area is a module under `src/<area>/`: `mod.rs` holds the logic, `python.rs` holds Python-only methods, wrappers and the area's Python module, and `tests.rs` holds Rust tests.
- Each area's Python module is an inline `#[pymodule(submodule, module = "libfleasion")] pub mod <area>` at the end of its `python.rs`. It lists the area's classes and constants with `#[pymodule_export]`, and its `///` comment becomes the module's `__doc__`.
- `lib.rs` adds each area's module to `_native` with one `#[pymodule_export] use crate::<area>::python::<area>;`.
- Each area has a `python/libfleasion/<area>.py`, the same three lines for every area: a docstring, `from ._native import adopt` and `adopt(__name__)`. On import, `adopt` puts the compiled module in `sys.modules` in its place, and importlib returns that instead. The file only exists so the import machinery and type checkers have a source to find; it names nothing.
- Code imports each area by its module, such as `libfleasion.spring`. The package root exports nothing, and `_native` is private: Ruff's `import-private-name` flags imports from it outside the package.
- Fleasion imports an area through a wrapper in `src/fleasion/utils/`, such as `utils/spring.py`, never from `libfleasion` directly.

## Choosing a style

- Merge by default: `#[pyclass]` goes on the Rust type, and the API both languages share is one `#[pymethods]` block in `mod.rs`, written as `pub fn`s.
- Python-only methods, such as dunders, Python-shaped constructors and conveniences, go in a second `#[pymethods]` block in `python.rs`, written as private `fn`s. PyO3's `multiple-pymethods` feature allows the second block.
- Wrap only when the type has lifetimes, generic parameters or borrowed data, or when Python needs a differently shaped API. The wrapper is `Py<Name>` with `#[pyclass(name = "<Name>")]`, lives in `python.rs`, owns its data, and borrows it for each call.

## Classes

- Every class sets `module = "libfleasion.<area>"`, since the classes are declared outside the area's inline module.
- Small value types are `frozen, eq, get_all, skip_from_py_object`, derive `Clone, Copy, Debug, PartialEq`, and define `__repr__` and `__getnewargs__`.
- Fields are exposed with `#[pyo3(get, set)]` rather than getter and setter methods.
- A type that Python may pass as a tuple implements `FromPyObject` itself, accepting either the class or a tuple.

## Values and errors

- A value with rules, such as a positive precision, is a newtype with `new() -> Result<Self, Error>`. Its `FromPyObject` checks Python input, and its `IntoPyObject` returns the plain Python value.
- Each area has error enums with `Display` and `std::error::Error`, plus `From<Error> for PyErr` mapping each variant to a specific Python exception. Methods return `Result<T, Error>` rather than `PyResult`, unless they need Python objects.
- Conversions from and to Python values and the `PyErr` mappings live in `python.rs`, next to the Python-only methods.

## Stubs, docs and checks

- Stubs are hand-written, with NumPy docstrings, and change in the same commit as the bindings. Each area is typed in `python/libfleasion/<area>.pyi`, matching its `module = "libfleasion.<area>"`. `_native.pyi` types only `adopt` and never changes when an area is added.
- `///` comments describe the Rust API and also become the runtime `__doc__`.
- Before merging: `cargo test` with `PYO3_PYTHON` set, Clippy with `-D warnings`, rustfmt, Ruff, strict Pyright and the Python tests. `uv run rust check` and `uv run rust test` run them.

## Commands

`uv run rust <command>` runs the same way on every platform, from anywhere in the repo. It lives in `src/fleasion/scripts/rust.py`, next to `uv run build`:

- `uv run rust test`: the Rust tests, then the Python tests in `tests/test_libfleasion_*.py`.
- `uv run rust check`: rustfmt, Clippy, Ruff and Pyright.
- `uv run rust fmt`: format the Rust and Python sources.
- `uv run rust clean`: remove the compiled module from `python/libfleasion/`, then build and install a fresh one.

## Gotchas

- `cargo test` and `cargo clippy` need `PYO3_PYTHON` set to the project's Python 3.15, such as `PYO3_PYTHON="$(uv python find)"`, because the crate links against it. `uv run rust` sets it. `build.rs` lets the test binaries find libpython at run time.
- An editable build writes the compiled module into `python/libfleasion/`. A leftover one there can shadow a newer build. Deleting it by hand leaves libfleasion unimportable, because uv sees no changed `cache-keys` file and skips the rebuild; `uv run rust clean` reinstalls it.
- maturin adds `cdylib` itself, so `Cargo.toml` sets no `crate-type`.
- uv only rebuilds when a file in `cache-keys` changes. A new kind of build input, such as a file read by `build.rs`, belongs there too.
- Don't add attributes behind `cfg_attr` inside `#[pyclass]` or `#[pymethods]`: PyO3 doesn't see them on stable Rust.
- `#[pymodule]` only works on inline modules, so an area's Python module can't be its `mod.rs`.
- An area's module has no import spec, so `importlib.reload` does not work on it.
