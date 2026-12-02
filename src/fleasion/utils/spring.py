"""A damped spring solved in closed form, so it can be read or retargeted at any time.

The spring lives in libfleasion, Fleasion's Rust core. Call sites import it
from here, so its implementation can change without touching them.
"""

from __future__ import annotations

from libfleasion.spring import (
    DEFAULT_PRECISION,
    UNIT_PRECISION,
    Spring,
    SpringState,
    SpringTuning,
)

__all__ = ['DEFAULT_PRECISION', 'UNIT_PRECISION', 'Spring', 'SpringState', 'SpringTuning']
