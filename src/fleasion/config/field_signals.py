"""Qt signals for each setting of a section, sent once its new value is validated.

Qt delivers them like any other signal. A change made on the thread the
section was created on, the GUI thread, reaches its handlers at once. A change
made on another thread is queued to that thread's event loop. A handler whose
receiver was destroyed is never called, not even for a change already queued.
"""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QObject, Signal

if TYPE_CHECKING:
    from pydantic import BaseModel
    from PySide6.QtCore import SignalInstance


class FieldSignals(QObject):
    """A signal per setting, looked up as ``events['name']``, and ``changed`` for any of them.

    ``changed`` carries the name of the setting that changed. Neither carries
    the value: handlers read the setting, which always gives the stored one.
    """

    changed = Signal(str)
    """Any setting of the section changed; sends its name."""

    _fields: frozenset[str] = frozenset()

    def __getitem__(self, field: str) -> SignalInstance:
        if field not in self._fields:
            msg = f'There is no setting named {field!r}'
            raise KeyError(msg)
        return cast('SignalInstance', getattr(self, field))


@cache
def field_signals_for(model: type[BaseModel]) -> type[FieldSignals]:
    """The ``FieldSignals`` class with one signal for each of the model's fields.

    Qt signals are declared on a class, so each section model gets its own.
    """
    fields = frozenset(model.model_fields)
    if clashes := sorted(field for field in fields if hasattr(QObject, field)):
        msg = f'{model.__name__} fields clash with QObject members: {", ".join(clashes)}'
        raise TypeError(msg)

    members: dict[str, object] = {field: Signal() for field in fields}
    members['_fields'] = fields
    return type(f'{model.__name__}Signals', (FieldSignals,), members)
