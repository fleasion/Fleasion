"""A time slider that gives up its time label before it gets too short to use."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from fleasion.widgets.jump_slider import JumpSlider
from fleasion.widgets.text import fit_label_to

if TYPE_CHECKING:
    from PySide6.QtGui import QResizeEvent

_MIN_SLIDER_WIDTH: Final = 80
"""The slider never gets narrower than this, so it can always be dragged."""

_ROOMY_SLIDER_WIDTH: Final = 140
"""The label only shows while it leaves the slider at least this wide."""


class Scrubber(QWidget):
    """A slider with a time label beside it, which hides when there is little room."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.slider = JumpSlider()
        self.time_label = QLabel()
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.addWidget(self.slider, stretch=1)
        self._layout.addWidget(self.time_label)

        # Leaves the label out, so it never keeps the window from shrinking
        self.setMinimumWidth(_MIN_SLIDER_WIDTH)

    def fit_time_to(self, widest: str) -> None:
        """Size the label for its widest text, and hide it if that leaves too little room."""
        fit_label_to(self.time_label, widest)
        self._show_time_if_roomy()

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._show_time_if_roomy()

    def _show_time_if_roomy(self) -> None:
        label_width = self.time_label.minimumWidth() + self._layout.spacing()
        self.time_label.setVisible(self.width() >= _ROOMY_SLIDER_WIDTH + label_width)
