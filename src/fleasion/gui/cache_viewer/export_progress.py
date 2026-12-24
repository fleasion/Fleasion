"""The window that counts assets while they are exported in the background."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Final

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QProgressDialog

from fleasion.localization import tr

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

_SHOW_AFTER_MS: Final = 500
"""How long an export runs before the window shows, so quick ones never flash it."""


class ExportProgress(QProgressDialog):
    """Counts exported assets and lets the user stop, without blocking the rest of the app."""

    exported = Signal(int)
    """Emitted from the export's thread with how many assets are done."""

    def __init__(self, parent: QWidget, title: str, total: int) -> None:
        super().__init__('', tr('ui.app.cancel'), 0, total, parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAutoClose(False)
        self.setAutoReset(False)
        self.setMinimumDuration(_SHOW_AFTER_MS)

        self._stop = threading.Event()
        self.canceled.connect(self._stop.set)
        self.exported.connect(self._show_count)
        self._show_count(0)

    @property
    def stopped(self) -> bool:
        """Whether the user stopped the export; safe to read from its thread."""
        return self._stop.is_set()

    def finish(self) -> None:
        """Close the window for good, once the export is over."""
        self.setAutoClose(True)
        self.reset()
        self.deleteLater()

    def _show_count(self, done: int) -> None:
        # A count that arrives after stopping would show the window again
        if self.stopped:
            return
        self.setLabelText(f'{done} / {self.maximum()}')
        self.setValue(done)
