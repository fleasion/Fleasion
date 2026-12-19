"""The two kinds of settings model, and how a change to a setting reaches the code that follows it.

A ``Record`` is a small frozen group of values, always replaced as a whole.

A ``Section`` holds settings the app changes one at a time. Assigning one:

1. validates the new value, holding the section's lock, so assignments made on
   two threads at once never undo each other;
2. compares the stored value with the one before, and stops if it's the same;
3. emits the section's ``changed`` signal with the setting's name.

Code follows settings with ``section.follow(owner, *names, slot=...)``, which
connects ``changed`` to the slot with the owner as Qt's context object. Qt then
runs the slot on the owner's thread, queueing changes made on other threads,
and removes the connection when the owner is deleted, along with any change
it had already queued. The connection hangs off the section, never off a
child of the owner, so a slot may refer to its owner without making a
reference cycle through Qt's object tree, which Python's garbage collector
can't take apart safely.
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
from PySide6.QtCore import SIGNAL, QObject, Signal

if TYPE_CHECKING:
    from collections.abc import Callable

    from PySide6.QtCore import SignalInstance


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


class _SectionSignals(QObject):
    changed = Signal(str)
    """A setting of the section changed; sends its name."""


_CHANGED: Final = SIGNAL('changed(QString)')
"""``_SectionSignals.changed``, spelled the way ``QObject.connect`` takes it with a context."""


class Subscription:
    """Runs a slot whenever one of the settings it follows changes, until it ends.

    With an owner, it ends when the owner is deleted, even if nothing keeps a
    reference to it. Without one, it ends when the caller drops it.
    """

    def __init__(
        self,
        signals: _SectionSignals,
        owner: QObject | None,
        fields: frozenset[str],
        slot: Callable[[], object],
    ) -> None:
        self._fields = fields
        self._slot = slot

        # With an owner, the connection keeps the subscription alive until Qt
        # removes it along with the owner. Without one, it holds the
        # subscription only weakly, so the caller decides how long it lasts.
        # Qt is given a plain function either way: PySide calls a bound
        # method of a non-Qt object with the wrong ``self`` when given a context
        if owner is not None:
            kept = self

            def forward(field: str) -> None:
                kept(field)

            self._connection = QObject.connect(signals, _CHANGED, owner, forward)
            return

        alive = weakref.ref(self)

        def forward_while_alive(field: str) -> None:
            if (subscription := alive()) is not None:
                subscription(field)

        self._connection = QObject.connect(signals, _CHANGED, signals, forward_while_alive)

    def cancel(self) -> None:
        """Stop running the slot, before the subscription would end on its own."""
        QObject.disconnect(self._connection)

    def __call__(self, field: str) -> None:
        """Run the slot if ``field`` is one of the settings it follows."""
        if field in self._fields:
            self._slot()


class Section(BaseModel):
    """Settings the app changes one at a time, each announced when it changes."""

    model_config = ConfigDict(validate_assignment=True)

    _signals: _SectionSignals = PrivateAttr(default_factory=_SectionSignals)
    _assigning: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @field_validator('*', mode='wrap')
    @classmethod
    def _fall_back(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        return _default_on_error(value, handler)

    @property
    def changed(self) -> SignalInstance:
        """Sends a setting's name after its stored value changes."""
        return self._signals.changed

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
        return Subscription(self._signals, owner, frozenset(fields), slot)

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
            self._signals.changed.emit(name)

    @override
    def __eq__(self, other: object) -> bool:
        # Each section has its own signals and lock, so compare only the settings
        if not isinstance(other, Section):
            return NotImplemented
        return type(self) is type(other) and self.__dict__ == other.__dict__

    # Settings change, so a section can't be hashed
    __hash__ = None
