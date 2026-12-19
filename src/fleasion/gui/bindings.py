"""Keep controls in step with the one setting each of them shows.

A control records the user's choice by assigning the setting, and redraws
when that setting changes, whoever changed it. Nothing else needs to know the
control exists, so no window refreshes another by hand.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, get_origin

from PySide6.QtCore import QObject, QSignalBlocker, Slot

if TYPE_CHECKING:
    from collections.abc import Callable

    from PySide6.QtCore import SignalInstance
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QSpinBox

    from fleasion.config.settings import Section


class Follower(QObject):
    """Runs a slot when any of the signals it listens to fires, while its owner lives.

    It's the owner's child, so Qt deletes it with the owner and then never
    calls it again, even for a change already queued from another thread.
    """

    def __init__(self, owner: QObject | None, slot: Callable[[], object]) -> None:
        super().__init__(owner)
        self._slot = slot
        self._signals: list[SignalInstance] = []

    def listen(self, signal: SignalInstance) -> Follower:
        signal.connect(self.run)
        self._signals.append(signal)
        return self

    def stop(self) -> None:
        """Stop following before the owner goes."""
        for signal in self._signals:
            signal.disconnect(self.run)
        self._signals.clear()

    @Slot()
    def run(self) -> None:
        self._slot()


def follow(owner: QObject, section: Section, field: str, slot: Callable[[], object]) -> Follower:
    """Run ``slot`` on the owner's thread whenever one setting changes, while ``owner`` lives.

    The slot takes no arguments and reads the setting itself, so it always
    sees the stored, validated value.
    """
    return Follower(owner, slot).listen(section.events[field])


def _require(section: Section, field: str, kind: type) -> None:
    """Refuse to bind a control to a setting whose values it can't show."""
    info = type(section).model_fields.get(field)
    annotation = info.annotation if info is not None else None
    if get_origin(annotation) is not kind and annotation is not kind:
        msg = f'{type(section).__name__}.{field} holds {annotation}, not {kind.__name__}'
        raise TypeError(msg)


def bind_check(control: QAbstractButton | QAction, section: Section, field: str) -> None:
    """Show one boolean setting in a checkable control, and record the user's choice."""
    _require(section, field, bool)

    def show() -> None:
        with QSignalBlocker(control):
            control.setChecked(getattr(section, field))

    def record(checked: bool) -> None:
        setattr(section, field, checked)

    follow(control, section, field, show)
    show()
    control.toggled.connect(record)


def bind_member(
    control: QAbstractButton | QAction, section: Section, field: str, item: str
) -> None:
    """Show whether a list setting holds ``item`` in a checkable control, and add or remove it."""
    _require(section, field, Sequence)

    def show() -> None:
        with QSignalBlocker(control):
            control.setChecked(item in getattr(section, field))

    def record(checked: bool) -> None:
        current: Sequence[str] = getattr(section, field)
        others = [value for value in current if value != item]
        setattr(section, field, [*others, item] if checked else others)

    follow(control, section, field, show)
    show()
    control.toggled.connect(record)


def bind_value(control: QSpinBox, section: Section, field: str) -> None:
    """Show one whole-number setting in a spin box, and record the user's choice."""
    _require(section, field, int)

    def show() -> None:
        with QSignalBlocker(control):
            control.setValue(getattr(section, field))

    def record(value: int) -> None:
        setattr(section, field, value)

    follow(control, section, field, show)
    show()
    control.valueChanged.connect(record)


def show_choice(control: QComboBox, section: Section, field: str) -> None:
    """Select the item whose data matches one setting, whenever that setting changes.

    Choosing an item usually has consequences beyond storing it, so recording
    the choice is left to the caller.
    """

    def show() -> None:
        with QSignalBlocker(control):
            control.setCurrentIndex(max(0, control.findData(getattr(section, field))))

    follow(control, section, field, show)
    show()
