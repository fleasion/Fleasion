"""Keep controls in step with the one setting each of them shows.

A control records the user's choice by assigning the setting, and redraws
when that setting changes, whoever changed it. Nothing else needs to know the
control exists, so no window refreshes another by hand.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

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

    # A plain function, so psygnal never inspects a Qt object that may already be deleted
    def run() -> None:
        slot()

    signal.connect(run, thread='main')

    def release() -> None:
        signal.disconnect(run)  # pyright: ignore[reportUnknownMemberType]

    owner.destroyed.connect(release)


def bind_check(control: QAbstractButton | QAction, section: Section, field: str) -> None:
    """Show one boolean setting in a checkable control, and record the user's choice."""

    def show() -> None:
        with QSignalBlocker(control):
            control.setChecked(bool(getattr(section, field)))

    def record(checked: bool) -> None:
        setattr(section, field, checked)

    follow(control, section, field, show)
    show()
    control.toggled.connect(record)


def bind_member(
    control: QAbstractButton | QAction, section: Section, field: str, item: str
) -> None:
    """Show whether a list setting holds ``item`` in a checkable control, and add or remove it."""

    def show() -> None:
        with QSignalBlocker(control):
            control.setChecked(item in getattr(section, field))

    def record(checked: bool) -> None:
        current: list[str] = getattr(section, field)
        others = [value for value in current if value != item]
        setattr(section, field, [*others, item] if checked else others)

    follow(control, section, field, show)
    show()
    control.toggled.connect(record)


def bind_value(control: QSpinBox, section: Section, field: str) -> None:
    """Show one whole-number setting in a spin box, and record the user's choice."""

    def show() -> None:
        with QSignalBlocker(control):
            control.setValue(int(getattr(section, field)))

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
