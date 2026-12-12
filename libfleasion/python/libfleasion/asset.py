"""Swapped on import for the asset module built in Rust, typed in `asset.pyi`."""

from ._native import adopt

adopt(__name__)
