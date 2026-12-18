"""Live language selection on a grid that reflows to the dialog's width."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QPushButton, QWidget

from fleasion.localization import available_languages, tr

from .page import SetupPage

if TYPE_CHECKING:
    from PySide6.QtGui import QResizeEvent
    from PySide6.QtWidgets import QAbstractButton


#
# Grid metrics
#

MAX_COLUMNS: Final = 4
"""Most languages shown side by side, when the dialog is wide enough."""

CHOICE_HEIGHT: Final = 48
"""Height of each language button."""

CHOICE_PADDING: Final = 30
"""Horizontal room each button keeps beyond the widest language name."""

GRID_SPACING: Final = 10
"""Gap between language buttons."""


class LanguagePage(SetupPage):
    def __init__(self, language: str) -> None:
        super().__init__()
        self._languages = available_languages()
        self.choices = QButtonGroup(self)

        # Language names are always shown in their own script, so they never need translating
        for index, (code, name) in enumerate(self._languages):
            button = QPushButton(name)
            button.setCheckable(True)
            button.setChecked(code == language)
            button.setAutoDefault(False)
            button.setMinimumHeight(CHOICE_HEIGHT)
            self.choices.addButton(button, index)

        # Keep choices in place when previewing a right-to-left language
        grid = QWidget()
        grid.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self._grid = QGridLayout(grid)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(GRID_SPACING)
        self.body.addWidget(grid)

        # Every cell fits the widest name, so columns line up in any language
        metrics = self.fontMetrics()
        widest = max(metrics.horizontalAdvance(name) for _code, name in self._languages)
        self._cell_width = widest + CHOICE_PADDING
        self._columns = MAX_COLUMNS
        self._arrange()

    @property
    def preferred_width(self) -> int:
        """Width the grid needs to show every column."""
        return MAX_COLUMNS * self._cell_width + (MAX_COLUMNS - 1) * GRID_SPACING

    def selected_language(self) -> str:
        code, _name = self._languages[self.choices.checkedId()]
        return code

    def button_for(self, code: str) -> QAbstractButton:
        index = next(i for i, (known, _name) in enumerate(self._languages) if known == code)
        return self.choices.button(index)

    def _arrange(self) -> None:
        for index, button in enumerate(self.choices.buttons()):
            row, column = divmod(index, self._columns)
            self._grid.removeWidget(button)
            self._grid.addWidget(button, row, column)

    @override
    def resizeEvent(self, event: QResizeEvent, /) -> None:
        super().resizeEvent(event)

        # Fit as many whole cells as the viewport allows
        fits = (self.viewport().width() + GRID_SPACING) // (self._cell_width + GRID_SPACING)
        columns = max(1, min(MAX_COLUMNS, fits))
        if columns != self._columns:
            self._columns = columns
            self._arrange()

    @override
    def translate(self) -> None:
        self.set_heading(tr('language.picker.title'), tr('language.picker.prompt'))
