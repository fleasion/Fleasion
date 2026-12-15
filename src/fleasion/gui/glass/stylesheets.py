"""Limit Glass style sheets to controls that need extra padding or popup transparency."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QPlainTextEdit, QTextEdit
from shiboken6 import isValid

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication, QWidget


# Qt can recreate a popup's Python wrapper while the native widget stays alive
_PREFIX = 'glassStylePrefix'


class ControlStyles:
    def __init__(self) -> None:
        self._stylesheet = ''

    def apply(self, app: QApplication, stylesheet: str) -> None:
        self._stylesheet = stylesheet
        for window in app.topLevelWidgets():
            if not isValid(window):
                continue
            self.polish(window)
            if window.parentWidget() is None:
                for kind in (QTextEdit, QPlainTextEdit):
                    for editor in window.findChildren(kind):
                        self.polish(editor)

    def polish(self, widget: QWidget) -> None:
        # A root stylesheet forces every child through Qt's stylesheet proxy
        if not isinstance(widget, QTextEdit | QPlainTextEdit) and not (
            widget.isWindow() and widget.metaObject().className() == 'QComboBoxPrivateContainer'
        ):
            return

        previous = widget.property(_PREFIX)
        local = widget.styleSheet()
        if isinstance(previous, str):
            local = local.removeprefix(previous)
        combined = self._stylesheet + local
        if widget.styleSheet() != combined:
            widget.setProperty(_PREFIX, self._stylesheet)
            widget.setStyleSheet(combined)

    def restore(self, app: QApplication) -> None:
        self._stylesheet = ''
        for widget in app.allWidgets():
            if not isValid(widget):
                continue
            prefix = widget.property(_PREFIX)
            if isinstance(prefix, str):
                widget.setProperty(_PREFIX, None)
                widget.setStyleSheet(widget.styleSheet().removeprefix(prefix))
