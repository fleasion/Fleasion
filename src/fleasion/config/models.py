"""The two kinds of settings model, and how a change to a setting reaches the code that follows it.

A ``Record`` is a small frozen group of values, always replaced as a whole.

A ``Section`` holds settings the app changes one at a time. Assigning one:

1. validates the new value, holding the section's lock, so assignments made on
   two threads at once never undo each other;
2. compares the stored value with the one before, and stops if it's the same;
3. emits ``changed`` with the section and the setting's name.

Every section emits through the one ``_CHANGES`` object, which is never
deleted. Sections stay plain Python objects: the garbage collector frees them
on whatever thread it runs, and a Qt object freed that way can deadlock or
crash. ``_CHANGES`` belongs to the app's thread, so import this module on that
thread, or after the ``QApplication`` exists.

Code follows settings with ``section.follow(owner, *names, slot=...)``, or
``section.on_change(owner, slot)`` for every setting. Either connects
``changed`` to the slot with the owner as Qt's context object. Qt then runs
the slot on the owner's thread, queueing changes made on other threads, and
removes the connection when the owner is deleted, along with any change it
had already queued. A slot may refer to its owner: the connection belongs to
``_CHANGES``, not to a child of the owner, so it makes no reference cycle
through Qt's object tree.
"""

from __future__ import annotations

import threading
import weakref
from typing import TYPE_CHECKING, Any, Final, Self, override

from pydantic import (
    BaseModel,
    ConfigDict,
    PrivateAttr,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
)
from pydantic_core import PydanticUseDefault
from PySide6.QtCore import SIGNAL, QCoreApplication, QObject, Signal

if TYPE_CHECKING:
    from collections.abc import Callable


def _default_on_error(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
    """A bad value resets only its own field, never the whole model."""
    try:
        return handler(value)
    except ValidationError:
        raise PydanticUseDefault from None


class Record(BaseModel):
    """A small group of values that's always replaced as a whole.

    It's frozen because a section only notices assignments to its own
    settings: a value changed inside a record would be neither announced nor
    saved. Values a newer build added are kept, so saving here doesn't drop them.
    """

    model_config = ConfigDict(frozen=True, extra='allow')

    @field_validator('*', mode='wrap')
    @classmethod
    def _fall_back(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        return _default_on_error(value, handler)

    def replace(self, **changes: object) -> Self:
        """A validated copy with some values changed, keeping those a newer build added."""
        return self.model_validate({**self.model_dump(), **changes})


class _Changes(QObject):
    changed = Signal(object, str)
    """A section's setting changed; sends the section and the setting's name."""


_CHANGES: Final = _Changes()
"""Where every section announces its changes; it lives as long as the process."""

# Owner-less subscriptions run on its thread, which must outlive any worker
# thread that happens to import this module first
if (_app := QCoreApplication.instance()) is not None:
    _CHANGES.moveToThread(_app.thread())

_CHANGED: Final = SIGNAL('changed(PyObject,QString)')
"""``_Changes.changed``, spelled the way ``QObject.connect`` takes it with a context."""


class Subscription:
    """Runs a slot whenever a section's setting changes, until it ends.

    With an owner, it ends when the owner is deleted, even if nothing keeps a
    reference to it. Without one, it ends when the caller drops it.
    """

    def __init__(
        self, section: Section, owner: QObject | None, run: Callable[[str], object]
    ) -> None:
        self._section = weakref.ref(section)
        self._run = run

        # With an owner, the connection keeps the subscription alive until Qt
        # removes it along with the owner. Without one, it holds the
        # subscription only weakly, so the caller decides how long it lasts.
        # Qt is given a plain function either way: PySide calls a bound
        # method of a non-Qt object with the wrong ``self`` when given a context
        if owner is not None:
            kept = self

            def forward(section: object, field: str) -> None:
                kept(section, field)

            self._connection = QObject.connect(_CHANGES, _CHANGED, owner, forward)
            return

        alive = weakref.ref(self)

        def forward_while_alive(section: object, field: str) -> None:
            if (subscription := alive()) is not None:
                subscription(section, field)

        self._connection = QObject.connect(_CHANGES, _CHANGED, _CHANGES, forward_while_alive)
        # Disconnecting by handle is safe on whatever thread the collector runs
        weakref.finalize(self, QObject.disconnect, self._connection)

    def cancel(self) -> None:
        """Stop running the slot, before the subscription would end on its own."""
        QObject.disconnect(self._connection)

    def __call__(self, section: object, field: str) -> None:
        """Run the slot if ``section`` is the one this follows."""
        if section is self._section():
            self._run(field)


class Section(BaseModel):
    """Settings the app changes one at a time, each announced when it changes."""

    model_config = ConfigDict(validate_assignment=True)

    _assigning: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @field_validator('*', mode='wrap')
    @classmethod
    def _fall_back(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        return _default_on_error(value, handler)

    def follow(
        self, owner: QObject | None, *fields: str, slot: Callable[[], object]
    ) -> Subscription:
        """Run ``slot`` whenever one of ``fields`` changes, while ``owner`` lives.

        The slot takes no arguments and reads the settings itself, so it always
        sees the stored, validated values. With no owner, the subscription
        lasts as long as the caller keeps a reference to it.

        Raises
        ------
        TypeError
            If no field is given.
        KeyError
            If a field isn't a setting of this section.
        """
        if not fields:
            msg = 'follow needs at least one setting'
            raise TypeError(msg)
        if unknown := [field for field in fields if field not in type(self).model_fields]:
            msg = f'{type(self).__name__} has no setting named {", ".join(unknown)}'
            raise KeyError(msg)
        followed = frozenset(fields)

        def run(field: str) -> None:
            if field in followed:
                slot()

        return Subscription(self, owner, run)

    def on_change(self, owner: QObject | None, slot: Callable[[str], object]) -> Subscription:
        """Run ``slot`` with a setting's name whenever any setting changes, while ``owner`` lives.

        With no owner, the subscription lasts as long as the caller keeps a
        reference to it.
        """
        return Subscription(self, owner, slot)

    @override
    def __setattr__(self, name: str, value: Any) -> None:
        if name not in type(self).model_fields:
            super().__setattr__(name, value)
            return

        # Validating an assignment rebuilds every value of the model, so two at
        # once could undo each other. Compare what was stored, not what was given
        with self._assigning:
            before = getattr(self, name)
            super().__setattr__(name, value)
            changed = getattr(self, name) != before
        if changed:
            _CHANGES.changed.emit(self, name)

    @override
    def __eq__(self, other: object) -> bool:
        # Each section has its own lock, so compare only the settings
        if not isinstance(other, Section):
            return NotImplemented
        return type(self) is type(other) and self.__dict__ == other.__dict__

    # Settings change, so a section can't be hashed
    __hash__ = None
