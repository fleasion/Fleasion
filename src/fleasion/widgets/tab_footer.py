"""Shared tab footer geometry, based on the Replacer footer."""

from __future__ import annotations

from typing import Final

from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

# Space between the window edge and the footer's controls
_EDGE: Final = 6


class TabFooter(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.content_layout = QHBoxLayout(self)
        # The buttons sit in the window's bottom corners, as far from the side as
        # from the bottom, like the title bar's tabs and controls at the top
        self.content_layout.setContentsMargins(_EDGE, 4, _EDGE, _EDGE)
