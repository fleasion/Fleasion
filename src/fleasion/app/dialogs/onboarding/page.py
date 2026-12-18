"""Shared metrics, fonts and layout for the scrollable setup pages."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

if TYPE_CHECKING:
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QLayout


#
# Metrics
#

BODY_POINT_SIZE: Final = 11.0
"""Smallest text size in the dialog, whatever the system font."""

TITLE_SCALE: Final = 1.8
"""How much larger a page title is than its body text."""

CONTROL_HEIGHT: Final = 42
"""Minimum height of every button, check box and combo box."""

SECTION_SPACING: Final = 22
"""Gap between the sections of a page."""

HEADER_SPACING: Final = 8
"""Gap between a page title and its intro."""

CARD_MARGINS: Final = (18, 16, 18, 16)
"""Padding inside a card: left, top, right, bottom."""


#
# Building blocks
#


def page_font(*, bold: bool = False, scale: float = 1.0) -> QFont:
    """The application font, raised to the dialog's minimum size."""
    font = QApplication.font()
    font.setPointSizeF(max(BODY_POINT_SIZE, font.pointSizeF()) * scale)
    font.setBold(bold)
    return font


def paragraph(*, bold: bool = False) -> QLabel:
    """A word-wrapped label for body text."""
    label = QLabel()
    label.setWordWrap(True)
    if bold:
        label.setFont(page_font(bold=True))
    return label


def card(layout: QLayout) -> QFrame:
    """A raised panel holding ``layout``; Glass paints it as a frosted pane."""
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.StyledPanel)
    frame.setFrameShadow(QFrame.Shadow.Raised)
    layout.setContentsMargins(*CARD_MARGINS)
    frame.setLayout(layout)
    return frame


#
# Pages
#


class SetupPage(QScrollArea):
    """One step of the setup dialog, scrolling so long translations never push the controls away.

    Attributes
    ----------
    footer : QWidget or None
        A control the dialog keeps visible between the scrolling body and the
        navigation buttons while this page is shown.
    """

    complete_changed = Signal()
    """Emitted when ``is_complete()`` may have changed."""

    def __init__(self) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setFont(page_font())
        self.footer: QWidget | None = None

        content = QWidget()
        content.setAutoFillBackground(False)
        self.setWidget(content)

        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.body.setSpacing(SECTION_SPACING)

        # Title and intro
        self.title = paragraph()
        self.title.setFont(page_font(bold=True, scale=TITLE_SCALE))
        self.intro = paragraph()

        header = QVBoxLayout()
        header.setSpacing(HEADER_SPACING)
        header.addWidget(self.title)
        header.addWidget(self.intro)
        self.body.addLayout(header)

    def set_heading(self, title: str, intro: str = '') -> None:
        self.title.setText(title)
        self.intro.setText(intro)
        self.intro.setVisible(bool(intro))
        self.setAccessibleName(title)

    def is_complete(self) -> bool:
        """Whether the user may move past this page."""
        return True

    def translate(self) -> None:
        """Set every visible string in the active language."""
        raise NotImplementedError
