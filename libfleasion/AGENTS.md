# libfleasion

Fleasion's Rust code: one crate, usable from Rust as a plain library and built by maturin into the Python package `libfleasion`. The Python bindings are behind the `python` feature, and mimalloc as the global allocator behind the `mimalloc` feature, both off by default; `[tool.maturin]` turns them on. It is a uv workspace member of the Fleasion repo, so `uv sync` or `uv run` at the root builds and installs it, and rebuilds it when a file in `[tool.uv] cache-keys` changes.

## Layout

- One crate. Each area is a module under `src/<area>/`: `mod.rs` holds the logic, `python.rs` holds the Python bindings, wrappers and the area's Python module, and `tests.rs` holds Rust tests.
- The logic never needs PyO3. Each area declares `#[cfg(feature = "python")] pub(crate) mod python;`, gates its `use pyo3::prelude::*;` the same way, and `lib.rs` gates `_native`. A helper that both the logic and the bindings use, such as `rbx::Format::name`, lives with the logic, never in `python.rs`.
- Each area's Python module is an inline `#[pymodule(submodule, module = "libfleasion")] pub mod <area>` at the end of its `python.rs`. It lists the area's classes and constants with `#[pymodule_export]`, and its `///` comment becomes the module's `__doc__`.
- `lib.rs` adds each area's module to `_native` with one `#[pymodule_export] use crate::<area>::python::<area>;`.
- Each area has a `python/libfleasion/<area>.py`, the same three lines for every area: a docstring, `from ._native import adopt` and `adopt(__name__)`. On import, `adopt` puts the compiled module in `sys.modules` in its place, and importlib returns that instead. The file only exists so the import machinery and type checkers have a source to find; it names nothing.
- Code, Fleasion included, imports each area by its module, such as `libfleasion.spring`. The package root exports nothing, and `_native` is private: Ruff's `import-private-name` flags imports from it outside the package.

## Choosing a style

- Merge by default: the Rust type is the Python class, through `#[cfg_attr(feature = "python", pyclass(...))]` on it, except for enums of unit variants, which become `enum.Enum` classes (see API shape). Everything inside the `pyclass(...)` arguments, such as `frozen` or `get_all`, works behind `cfg_attr`.
- In `mod.rs`, each type has a plain `impl` block for its constructors, accessors and any method that Python calls with default arguments, and a `#[cfg_attr(feature = "python", pymethods)]` block for the methods both languages call the same way. The gated block holds no attribute but `///` comments: no `#[new]`, `#[getter]`, `#[setter]`, `#[staticmethod]` or `#[pyo3(...)]`.
- Everything that needs one of those attributes goes in a `#[pymethods]` block in `python.rs`, written as private `fn`s that forward to the Rust API: `#[new] fn py_new`, `#[getter] fn get_<name>`, `#[setter] fn set_<name>` (or `#[setter(<name>)] fn py_set_<name>` when the Rust API already has `set_<name>`), and `#[pyo3(name = "<name>", signature = (...))] fn py_<name>` for defaults. Dunders and Python-only conveniences go there too. PyO3's `multiple-pymethods` feature allows several blocks. A free function with a `#[pyfunction]` gets the same kind of forwarder.
- Wrap only when the type has lifetimes, generic parameters or borrowed data, or when Python needs a differently shaped API. The wrapper is `Py<Name>` with `#[pyclass(name = "<Name>")]`, lives in `python.rs`, owns its data, and borrows it for each call.

## Classes

- Every class sets `module = "libfleasion.<area>"`, since the classes are declared outside the area's inline module.
- Small value types are `frozen, eq, get_all`, derive `Clone, Copy, Debug, PartialEq`, and define `__repr__` and `__getnewargs__`.
- Fields are exposed with `get_all` on the gated `pyclass` when every field is public to Python; otherwise with `#[getter]` and `#[setter]` forwarders in `python.rs`, carrying the field's `///` comment. `#[pyo3(get, set)]` on a field can't be gated, so it's never used.
- A type that Python may pass as a tuple implements `FromPyObject` itself, accepting either the class or a tuple.

## Values and errors

- A value with rules, such as a positive precision, is a newtype with `new() -> Result<Self, Error>`. Its `FromPyObject` checks Python input, and its `IntoPyObject` returns the plain Python value.
- Each area has error enums with `Display` and `std::error::Error`, plus `From<Error> for PyErr` mapping each variant to a specific Python exception. Methods return `Result<T, Error>` rather than `PyResult`, unless they need Python objects.
- Conversions from and to Python values and the `PyErr` mappings live in `python.rs`, next to the Python-only methods.

## API shape

- Closed sets are enums on both sides, and in Python a real `enum.Enum`, such as `animation.Rig`, `asset.AssetKind` or `keyscan.Client`, so members can be iterated, looked up by name or value, pickled and compared with `is`. A Rust `enum` of unit variants gets no `pyclass`: `python.rs` implements `crate::python::enums::PyEnum` for it (class name, module, docstring, every variant, and each member's `str` value, which `str()` also gives) and invokes `py_enum!` for its conversions, and the module's `#[pymodule_init]` adds the class with `enums::add`. Members are named in `SCREAMING_SNAKE_CASE`, except `rbx.Format`, which keeps Roblox's type names, as its value classes do. Properties and static methods computed in Rust go in `PyEnum::extend_class`, through `enums::add_property` and `enums::add_static_method`, such as `AssetKind.extension`, `Format.default` or `TextureMap.from_index`. A function taking an enum accepts only its members: never the member's name or value, nor a member of another enum. Stubs declare `class Rig(Enum)` with each member's real value.
- Types that share a shape share a contract, named the same on both sides: a Rust trait, such as `mesh::TriangleMesh` and `mesh::MeshVertex`, which `mesh::Mesh` and `csg::CsgMesh` implement, or `tls::RecordCipher`, which every TLS record cipher implements, and a runtime-checkable `typing.Protocol` of the same name in Python. Protocols are typing constructs, so they are written in Python, in a private module such as `python/libfleasion/_mesh_protocols.py`, which the area's `#[pymodule_init]` re-exports and its stub imports. Python names match the Rust ones, such as `csg.CsgMesh`, so no two areas have classes of the same name.
- Binary data is `bytes`, never hex: hex is only for display. Client randoms, secrets and file contents are bytes on both sides.
- A module-level shortcut is named for what it returns, as `<input>_to_<output>`, such as `texture.ktx_to_png` or `mesh.obj_to_mesh`, never with the name of a class method that returns something else.
- Values are typed classes, never dicts or tuples: a function that gives back several things returns a class naming them, such as `keyscan.SoberScan` or `tls.Tls12Keys`, on both sides. A structured value is a frozen class compared by value, such as `rbx.Vector3` or `rbx.CFrame`; a collection of them is a `dict` or `list` of those classes. `rbx` property values are Python scalars for the plain formats and a class for every other, and `Instance.set_property` infers the format from the value's type, with `format=` only where one type stands for several formats.
- `str` is for human text only: names, labels, URIs and messages. Text formats come out as UTF-8 bytes, such as `to_obj`, and go in as a `TextSource`.
- Inputs take everything that makes sense: see Files below.
- Rust owns whole outputs. A converter writes every file of its result, such as `csg.decompose_to` writing an OBJ and its material library, so Python never completes an output from templates of its own.

## Files

- A reader takes `impl Into<Source<'a>>` from `crate::source`: the data itself (`&[u8]`, `&Vec<u8>`, `&[u8; N]`) or a file (`&Path`, `&PathBuf`), which it reads itself. Text input, such as OBJ, takes `impl Into<TextSource<'a>>`: a `&str` is the text, bytes are its encoding, and a path is a file; bytes and files are decoded as UTF-8 with invalid sequences replaced. A `&str` is never a path.
- Readers take an asset as Roblox delivers it: `compression::unwrap` removes a CDN metadata header (`RBXH`) and a Zstandard or gzip wrapper before any area parses the data, so callers never decompress or strip first.
- A file that can't be read is a `source::FileError`, holding the path, the `io::ErrorKind` and the message. Each area's error has a `File` variant for it, and Python raises it as the matching `OSError` subclass, such as `FileNotFoundError`. Predicates such as `is_mesh` and `classify` answer no instead of failing.
- Format-level functions that only ever see data in memory, such as `CsgMesh::read` on a MeshData blob or `strip_prefix`, keep taking `&[u8]`.
- In Python, one function takes both: `crate::python::PySource` accepts `bytes`, `bytearray` or an `os.PathLike`, and refuses a `str`; `PyTextSource` accepts a `str`, `bytes`, `bytearray` or an `os.PathLike`. Their `as_source()` gives the Rust `Source`, read without the GIL. Stubs type them as `_Source` and `_Text`, and an `out` path as `_Path`, imported from the private `python/libfleasion/_types.pyi`, which only type checkers read.
- A Python function that returns a file's bytes or text takes `out: Option<PathBuf>` as a keyword. With it, `crate::python::output` writes the result there through `source::write`, which creates missing parent directories, and the function returns `None`. Stubs type both forms with `@overload`.

## Stubs, docs and checks

- Stubs are hand-written, with NumPy docstrings, and change in the same commit as the bindings. Each area is typed in `python/libfleasion/<area>.pyi`, matching its `module = "libfleasion.<area>"`. `_native.pyi` types only `adopt` and never changes when an area is added.
- `///` comments describe the Rust API and also become the runtime `__doc__`. A forwarder in `python.rs` repeats the doc of what it forwards to.
- Before merging: `cargo test`, Clippy with `-D warnings` both without features and with `--features python`, rustfmt, Ruff, strict Pyright and the Python tests. `uv run rust check` and `uv run rust test` run them.

## Commands

`uv run rust <command>` runs the same way on every platform, from anywhere in the repo. It lives in `src/fleasion/scripts/rust.py`, next to `uv run build`:

- `uv run rust test`: the Rust tests, without the `python` feature, then the Python tests in `tests/test_libfleasion_*.py`, which cover the bindings.
- `uv run rust check`: rustfmt, Clippy with and without the `python` feature, Ruff and Pyright.
- `uv run rust fmt`: format the Rust and Python sources.
- `uv run rust clean`: remove the compiled module from `python/libfleasion/`, then build and install a fresh one.

## Gotchas

- Cargo commands with `--features python` need `PYO3_PYTHON` set to the project's Python 3.15, such as `PYO3_PYTHON="$(uv python find)"`, because the crate then links against it. `uv run rust` sets it. `build.rs` lets such test binaries find libpython at run time. Without the feature, Cargo needs no Python at all.
- `rust-analyzer.toml` turns on the `python` feature for rust-analyzer, so `python.rs` files aren't shown as inactive code.
- An editable build writes the compiled module into `python/libfleasion/`. A leftover one there can shadow a newer build. Deleting it by hand leaves libfleasion unimportable, because uv sees no changed `cache-keys` file and skips the rebuild; `uv run rust clean` reinstalls it.
- maturin adds `cdylib` itself, so `Cargo.toml` sets no `crate-type`.
- The built-in R6 and R15 rigs are baked into `src/animation/rigs/baked_rigs.bin` from the OBJ meshes and `model.rbxmx` beside it. After changing those, bake again with `FLEASION_BAKE_RIGS=1 cargo test baked_rigs`; otherwise that test fails.
- uv only rebuilds when a file in `cache-keys` changes. A new kind of build input, such as a file read by `build.rs`, belongs there too.
- PyO3 can't see attributes behind `cfg_attr` inside a `pyclass` or `pymethods` item on stable Rust, and ungated ones fail to compile without the feature, so field and method attributes such as `#[pyo3(get)]` or `#[new]` live only in `python.rs`. Gating the outer `pyclass` or `pymethods` attribute itself works.
- `#[pymodule]` only works on inline modules, so an area's Python module can't be its `mod.rs`.
- An area's module has no import spec, so `importlib.reload` does not work on it.
