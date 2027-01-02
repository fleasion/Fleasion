"""Swapped on import for the proxy module built in Rust, typed in `proxy.pyi`."""

from ._native import adopt

adopt(__name__)
