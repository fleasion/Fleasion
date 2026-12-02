"""A damped spring solved in closed form, so it can be read or retargeted at any time."""

from ._native import DEFAULT_PRECISION, UNIT_PRECISION, Spring, SpringState, SpringTuning

__all__ = ['DEFAULT_PRECISION', 'UNIT_PRECISION', 'Spring', 'SpringState', 'SpringTuning']
