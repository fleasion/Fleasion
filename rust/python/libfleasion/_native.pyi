"""Fleasion's compiled core: every area's classes, in one flat module.

Each area's classes are typed in its own stub, such as `spring.pyi`, and
re-exported here. Import them from their area module instead.
"""

from .spring import (
    DEFAULT_PRECISION as DEFAULT_PRECISION,
    UNIT_PRECISION as UNIT_PRECISION,
    Spring as Spring,
    SpringState as SpringState,
    SpringTuning as SpringTuning,
)
