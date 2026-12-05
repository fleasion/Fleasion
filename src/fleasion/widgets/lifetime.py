"""Python halves of Qt objects that must live exactly as long as their C++ halves.

A QObject subclass written in Python and parented to a widget Qt created itself,
such as the list inside a combo box or a file dialog, is kept by nothing on the
Python side but that widget's wrapper. Such wrappers come and go, and the
cycle between the two (the helper usually refers back to its widget) is free
for the garbage collector to take. The C++ object then lives on without its
Python state: the next event it filters fails on a missing attribute, a
connected method no longer resolves, and PySide can crash.

``keep_alive`` holds such an object until Qt destroys it.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtCore import QObject


# Released as each object's C++ half is destroyed
_kept: set[QObject] = set()


def keep_alive[T: QObject](obj: T) -> T:
    """Hold `obj` until Qt destroys it, and return it."""
    if obj not in _kept:
        _kept.add(obj)
        obj.destroyed.connect(partial(_kept.discard, obj))
    return obj
