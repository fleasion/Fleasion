"""Delete cache window."""

from __future__ import annotations

import threading
import time
from typing import ClassVar

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QTextEdit, QVBoxLayout, QWidget

from fleasion.localization import tr
from fleasion.utils import delete_cache, format_count, log_buffer
from fleasion.widgets.text import style_text
lazy from fleasion.proxy.addons.learned_locations import shared_learned_locations


class DeleteCacheWindow(QDialog):
    """Delete cache result window.

    This is the manual clear. Automatic clears on launch and exit call
    ``delete_cache`` directly and keep the learned CDN files.
    """

    _CLOSE_AFTER_DONE_MS = 500
    _live_windows: ClassVar[set[DeleteCacheWindow]] = set()

    log_signal = Signal(str)
    done_signal = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._worker_done = False
        self._dialog_finished = False
        self._live_windows.add(self)
        self.finished.connect(self._on_finished)
        self.setWindowTitle(tr('ui.gui.delete_cache.clear_cache'))
        self.setFixedSize(400, 200)

        # Set window flags to allow minimize
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )

        self._setup_ui()
        self._start_deletion()

    def _setup_ui(self) -> None:
        """Setup the UI."""
        layout = QVBoxLayout()
        layout.setContentsMargins(20, 20, 20, 20)

        # Title
        title_label = QLabel(tr('ui.gui.delete_cache.deleting_cache'))
        style_text(title_label, point_size=11, bold=True)
        layout.addWidget(title_label)

        # Status text area
        self.status_text = QTextEdit()
        self.status_text.setReadOnly(True)
        self.status_text.setFont(self._get_monospace_font())
        self.status_text.setFixedHeight(120)
        layout.addWidget(self.status_text)

        self.setLayout(layout)

        # Connect signals
        self.log_signal.connect(self._append_log)
        self.done_signal.connect(self._on_done)

    def _get_monospace_font(self):
        """Get a monospace font."""
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPointSize(9)
        return font

    def _append_log(self, message: str) -> None:
        """Append a log message."""
        self.status_text.append(message)

    def _on_done(self) -> None:
        """Called when deletion is complete."""
        self._worker_done = True
        self.status_text.append('\nDone.')
        if self._dialog_finished:
            self._release_if_finished()
            return
        # Keep the completion message visible briefly, then dismiss the
        # transient progress window.  This window is normally modeless, so
        # merely appending "Done." otherwise leaves it open indefinitely.
        QTimer.singleShot(self._CLOSE_AFTER_DONE_MS, self.accept)

    def _on_finished(self, _result: int) -> None:
        """Track dialog closure without releasing it before the worker exits."""
        self._dialog_finished = True
        self._release_if_finished()

    def _release_if_finished(self) -> None:
        """Release the process-wide keepalive once no worker can own this dialog."""
        if self._worker_done and self._dialog_finished:
            self._live_windows.discard(self)

    def _report(self, message: str) -> None:
        log_buffer.log('Cache', message)
        self.log_signal.emit(message)
        time.sleep(0.25)

    def _start_deletion(self) -> None:
        """Start the cache deletion in a background thread."""

        def perform() -> None:
            try:
                for msg in delete_cache():
                    self._report(msg)
                # A manual clear is a fresh start: forget learned CDN files too
                forgotten = shared_learned_locations().forget_locations()
                self._report(f'Forgot {format_count(forgotten, "learned CDN file")}')
            finally:
                self.done_signal.emit()

        thread = threading.Thread(target=perform, daemon=True)
        thread.start()


def show_delete_cache_window() -> None:
    """Clear the Roblox cache, reporting progress in its own window."""
    DeleteCacheWindow().show()


class ClearCacheButton(QPushButton):
    """The Clear Cache button shown in the footer of every tab."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(tr('ui.gui.delete_cache.clear_cache'), parent)
        self.clicked.connect(show_delete_cache_window)
