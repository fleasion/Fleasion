"""Type aliases the area stubs share, for typing only: nothing imports this at run time."""

from os import PathLike

type Path = str | PathLike[str]
"""A file to write to, as `crate::python::output` takes it."""

type Source = bytes | bytearray | PathLike[str]
"""Data or a file to read, as `crate::python::PySource` takes it. A `str` is never a path."""

type Text = str | bytes | bytearray | PathLike[str]
"""Text, its UTF-8 bytes or a file to read, as `crate::python::PyTextSource` takes it."""
