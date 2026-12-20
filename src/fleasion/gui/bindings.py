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
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QLineEdit, QSpinBox

    from fleasion.config.models import Section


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

    section.follow(control, field, slot=show)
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

    section.follow(control, field, slot=show)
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

    section.follow(control, field, slot=show)
    show()
    control.valueChanged.connect(record)


def bind_text(control: QLineEdit, section: Section, field: str) -> None:
    """Show one text setting in a line edit, and record it when editing finishes.

    Text being typed isn't recorded, so another setting changing meanwhile
    never replaces it.
    """
    _require(section, field, str)

    def show() -> None:
        # Redraw only a different value, which keeps the cursor and undo history
        stored: str = getattr(section, field)
        if control.text() != stored:
            with QSignalBlocker(control):
                control.setText(stored)

    def record() -> None:
        setattr(section, field, control.text())
        # Show the stored spelling even when validation made it the same as before
        show()

    section.follow(control, field, slot=show)
    show()
    control.editingFinished.connect(record)


def show_choice(control: QComboBox, section: Section, field: str) -> None:
    """Select the item whose data matches one setting, whenever that setting changes.

    Choosing an item usually has consequences beyond storing it, so recording
    the choice is left to the caller.
    """

    def show() -> None:
        with QSignalBlocker(control):
            control.setCurrentIndex(max(0, control.findData(getattr(section, field))))

    section.follow(control, field, slot=show)
    show()
