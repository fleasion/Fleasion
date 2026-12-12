"""Swapped on import for the mesh module built in Rust, typed in `mesh.pyi`."""

from ._native import adopt

adopt(__name__)
