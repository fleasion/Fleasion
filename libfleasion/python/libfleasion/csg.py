"""Swapped on import for the csg module built in Rust, typed in `csg.pyi`."""

from ._native import adopt

adopt(__name__)
