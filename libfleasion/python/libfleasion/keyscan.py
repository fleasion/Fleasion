"""Swapped on import for the key scanning module built in Rust, typed in `keyscan.pyi`."""

from ._native import adopt

adopt(__name__)
