"""Swapped on import for the texture module built in Rust, typed in `texture.pyi`."""

from ._native import adopt

adopt(__name__)
