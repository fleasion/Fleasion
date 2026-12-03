"""Swapped on import for the TLS module built in Rust, typed in `tls.pyi`."""

from ._native import adopt

adopt(__name__)
