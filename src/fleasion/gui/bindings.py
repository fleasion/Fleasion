"""Keep controls in step with the one setting each of them shows.

A control records the user's choice by assigning the setting, and redraws
when that setting changes, whoever changed it. Nothing else needs to know the
control exists, so no window refreshes another by hand.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, get_origin

from PySide6.QtCore import QSignalBlocker

if TYPE_CHECKING:
    from collections.abc import Callable

    from PySide6.QtCore import QObject
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QSpinBox

    from fleasion.config.settings import Section


def follow(owner: QObject, section: Section, field: str, slot: Callable[[], object]) -> None:
    """Run ``slot`` on the GUI thread whenever one setting changes, while ``owner`` lives.

    The slot takes no arguments and reads the setting itself, so it always
    sees the stored, validated value.
    """
    if field not in type(section).model_fields:
        msg = f'{type(section).__name__} has no setting named {field!r}'
        raise KeyError(msg)

    signal = section.events[field]
    alive = True

    # A plain function, so psygnal never inspects a Qt object that may already be
    # deleted. A change made on another thread can be queued just before the owner
    # goes, so the slot runs only while the owner lives
    def run() -> None:
        if alive:
            slot()

    signal.connect(run, thread='main')

    def release() -> None:
        nonlocal alive
        alive = False
        signal.disconnect(run)  # pyright: ignore[reportUnknownMemberType]

    owner.destroyed.connect(release)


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
