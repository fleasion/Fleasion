"""Telling the user about saved files that can't be read."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from fleasion.localization import tr
from fleasion.widgets.text import style_text

if TYPE_CHECKING:
    from pathlib import Path

    from PySide6.QtGui import QShowEvent

_explained: Final[set[Path]] = set()
"""Files the user has already been told about since Fleasion started."""


class UnreadableFileNotice(QLabel):
    """Tells the user, once per run, why a tab starts out empty and where their file is."""

    def __init__(self) -> None:
        super().__init__()
        self._path: Path | None = None
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setWordWrap(True)
        style_text(self, tone='warning')
        self.hide()

    def explain(self, path: Path) -> None:
        """Show the notice when the tab is next opened, unless the user has seen it."""
        if path in _explained:
            return
        self._path = path
        self.setText(tr('ui.gui.unreadable_files.kept', file=path.name, folder=str(path.parent)))
        self.show()

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._path is not None:
            _explained.add(self._path)
