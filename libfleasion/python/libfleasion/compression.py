"""Swapped on import for the compression module built in Rust, typed in `compression.pyi`."""

from ._native import adopt

adopt(__name__)
