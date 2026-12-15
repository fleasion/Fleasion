"""Dashboard page margins that follow the active style."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject

lazy from fleasion.gui import glass
lazy from fleasion.gui.theme import ThemeManager

if TYPE_CHECKING:
    from PySide6.QtWidgets import QLayout

    from fleasion.widgets.spacing import Margins


class MarginsForStyle(Protocol):
    """Gives a page's margins under Glass or the native style."""

    def __call__(self, *, glass: bool) -> Margins: ...


class PageMargins(QObject):
    """Keeps a page layout's margins in step with the active style."""

    def __init__(self, layout: QLayout, margins: MarginsForStyle) -> None:
        # Owned by the layout, so nothing keeps a reference and the connection ends with it
        super().__init__(layout)
        self._layout = layout
        self._margins = margins
        ThemeManager.events().changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self._layout.setContentsMargins(*self._margins(glass=glass.theme.active))
