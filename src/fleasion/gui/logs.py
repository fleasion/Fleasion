"""Logs window."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, override

from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QFontDatabase,
    QKeySequence,
    QShortcut,
    QShowEvent,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from fleasion.gui.bindings import bind_check
from fleasion.localization import tr
from fleasion.utils import LOGS_DIR, log_buffer, open_folder, time_tracker
from fleasion.utils.anonymize import anonymize_paths
from fleasion.utils.macos.proxy_helper import HELPER_LOG_DIR
from fleasion.widgets.spacing import GAP, PANEL_MARGINS
from fleasion.widgets.text import style_text
from fleasion.widgets.window_size import largest_opening_size

if TYPE_CHECKING:
    from fleasion.config.settings import Settings

_DEFAULT_SIZE = QSize(1000, 650)
"""Wide enough that most log lines do not wrap."""


class LogsWindow(QDialog):
    """Logs viewer window."""

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._settings = settings
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('ui.gui.logs.logs'))
        self.resize(_DEFAULT_SIZE.boundedTo(largest_opening_size(self)))
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )

        self._last_count = 0
        self._setup_ui()
        self._start_updates()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.setSpacing(GAP)

        self.text_edit = QTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setFont(self._get_monospace_font())
        layout.addWidget(self.text_edit)

        bottom = QHBoxLayout()
        bottom.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        bottom.setSpacing(GAP)

        copy_btn = QPushButton(tr('ui.gui.logs.copy_all'))
        copy_btn.setMinimumWidth(max(80, copy_btn.sizeHint().width()))
        copy_btn.clicked.connect(self._copy_all)
        bottom.addWidget(copy_btn)

        self._anonymize_chk = QCheckBox(tr('ui.gui.logs.anonymize_my_logs'))
        self._anonymize_chk.setToolTip(tr('ui.gui.logs.anonymize_my_logs_tooltip'))
        bind_check(self._anonymize_chk, self._settings, 'anonymize_logs')
        self._anonymize_chk.toggled.connect(self._reload_logs)
        bottom.addWidget(self._anonymize_chk)

        open_folder_btn = QPushButton(tr('ui.gui.logs.open_log_folder'))
        open_folder_btn.setMinimumWidth(max(110, open_folder_btn.sizeHint().width()))
        open_folder_btn.clicked.connect(lambda: open_folder(LOGS_DIR))
        bottom.addWidget(open_folder_btn)

        if sys.platform == 'darwin':
            open_helper_logs_btn = QPushButton(tr('ui.gui.logs.open_helper_logs'))
            open_helper_logs_btn.setMinimumWidth(max(118, open_helper_logs_btn.sizeHint().width()))
            open_helper_logs_btn.setToolTip(
                tr('ui.gui.logs.open_the_root_owned_macos_proxy_helper')
            )
            open_helper_logs_btn.clicked.connect(lambda: open_folder(HELPER_LOG_DIR))
            bottom.addWidget(open_helper_logs_btn)

        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText(tr('ui.gui.logs.search'))
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._on_search)
        bottom.addWidget(self._search_input, 1)

        self.time_label = QLabel()
        style_text(self.time_label, tone='muted', point_size=9)
        self._refresh_time_label()
        bottom.addWidget(self.time_label)

        layout.addLayout(bottom)
        self.setLayout(layout)

        # Scrolling, resizing and new lines each bring other matches into view
        scrollbar = self.text_edit.verticalScrollBar()
        scrollbar.valueChanged.connect(self._highlight_matches)
        scrollbar.rangeChanged.connect(self._highlight_matches)

        # Ctrl+F focuses the search bar
        shortcut = QShortcut(QKeySequence('Ctrl+F'), self)
        shortcut.activated.connect(self._focus_search)

        # Escape clears + unfocuses search
        esc = QShortcut(QKeySequence('Escape'), self._search_input)
        esc.activated.connect(self._clear_search)

    def _get_monospace_font(self) -> QFont:
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPointSize(10)
        return font

    def _focus_search(self) -> None:
        self._search_input.setFocus()
        self._search_input.selectAll()

    def _clear_search(self) -> None:
        self._search_input.clear()
        self.text_edit.setFocus()

    def _on_search(self, text: str) -> None:
        """Show the first occurrence of the search text, and highlight those in view."""
        if text:
            first = self.text_edit.document().find(text)
            if not first.isNull():
                self.text_edit.setTextCursor(first)
                self.text_edit.ensureCursorVisible()
        self._highlight_matches()

    def _highlight_matches(self) -> None:
        """Highlight the search text where it is in view, as a long log can have it on every line."""
        selections: list[QTextEdit.ExtraSelection] = []
        text = self._search_input.text()
        if text:
            corner = self.text_edit.viewport().rect().bottomRight()
            end = self.text_edit.cursorForPosition(corner).position()
            top = self.text_edit.cursorForPosition(QPoint(0, 0))
            top.movePosition(QTextCursor.MoveOperation.StartOfBlock)

            highlight = QTextCharFormat()
            highlight.setBackground(QColor('#f5c518'))
            highlight.setForeground(QColor('#000000'))
            match = self.text_edit.document().find(text, top)
            while not match.isNull() and match.selectionStart() <= end:
                selection = QTextEdit.ExtraSelection()
                selection.format = highlight
                selection.cursor = match
                selections.append(selection)
                match = self.text_edit.document().find(text, match)
        self.text_edit.setExtraSelections(selections)

    def _start_updates(self) -> None:
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update_logs)
        self.timer.start(250)
        self._update_logs()

        self.time_timer = QTimer(self)
        self.time_timer.timeout.connect(self._refresh_time_label)
        self.time_timer.start(1000)

    @override
    def showEvent(self, a0: QShowEvent) -> None:
        if not self.timer.isActive():
            self.timer.start(250)
        if not self.time_timer.isActive():
            self.time_timer.start(1000)

        self._update_logs()
        self._refresh_time_label()
        super().showEvent(a0)

    def _update_logs(self) -> None:
        count, new_logs = log_buffer.get_since(self._last_count)
        if count != self._last_count:
            scrollbar = self.text_edit.verticalScrollBar()
            was_at_bottom = scrollbar.value() >= scrollbar.maximum() - 4

            new_text = '\n'.join(new_logs)
            if self._settings.anonymize_logs:
                new_text = anonymize_paths(new_text)
            prefix = '\n' if self._last_count > 0 else ''

            cursor = QTextCursor(self.text_edit.document())
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText(prefix + new_text)

            self._last_count = count

            if was_at_bottom:
                scrollbar.setValue(scrollbar.maximum())

            self._highlight_matches()

    def _reload_logs(self) -> None:
        """Show every line again, with or without the user's name, and stay at the same place."""
        scrollbar = self.text_edit.verticalScrollBar()
        position = scrollbar.value()
        was_at_bottom = position >= scrollbar.maximum() - 4

        self.text_edit.clear()
        self._last_count = 0
        self._update_logs()
        if not was_at_bottom:
            scrollbar.setValue(position)

    def _copy_all(self) -> None:
        QApplication.clipboard().setText(self.text_edit.toPlainText())

    def _refresh_time_label(self) -> None:
        total = time_tracker.get_total_seconds()
        self.time_label.setText(
            tr('ui.gui.logs.time_wasted_value', value0=time_tracker.format_duration(total))
        )

    @override
    def closeEvent(self, a0: QCloseEvent) -> None:
        self.timer.stop()
        self.time_timer.stop()
        super().closeEvent(a0)
