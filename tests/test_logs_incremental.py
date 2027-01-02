from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from fleasion.gui import logs
from fleasion.utils import anonymize
from fleasion.utils import logging as fleasion_logging
from tests.config_fakes import config_with

if TYPE_CHECKING:
    import pytest
    from PySide6.QtWidgets import QApplication


def test_log_viewer_appends_new_entries_without_replacing_existing_text(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fleasion_logging, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(fleasion_logging, 'LOG_FILE', tmp_path / 'fleasion.log')
    buffer = fleasion_logging.LogBuffer()
    monkeypatch.setattr(logs, 'log_buffer', buffer)
    buffer.log('Test', 'first')
    window = logs.LogsWindow(config_with().settings)
    window.show()
    try:
        before = window.text_edit.toPlainText()
        assert 'first' in before
        window._search_input.setText('Test')  # pyright: ignore[reportPrivateUsage]
        assert len(window.text_edit.extraSelections()) == 1
        window._update_logs()  # pyright: ignore[reportPrivateUsage]
        assert window.text_edit.toPlainText() == before
        buffer.log('Test', 'second')
        window._update_logs()  # pyright: ignore[reportPrivateUsage]
        assert window.text_edit.toPlainText() == before + '\n' + buffer.get_all()[-1]
        assert len(window.text_edit.extraSelections()) == 2

        # Only what is in view is highlighted, wherever that is
        for number in range(500):
            buffer.log('Test', f'line {number}')
        window._update_logs()  # pyright: ignore[reportPrivateUsage]
        window._search_input.setText('line 300')  # pyright: ignore[reportPrivateUsage]
        assert window.text_edit.textCursor().selectedText() == 'line 300'
        assert len(window.text_edit.extraSelections()) == 1
        window._search_input.setText('line')  # pyright: ignore[reportPrivateUsage]
        assert 1 < len(window.text_edit.extraSelections()) < 100
        window.text_edit.verticalScrollBar().setValue(0)
        highlighted = {
            selection.cursor.blockNumber()  # pyright: ignore[reportAttributeAccessIssue]
            for selection in window.text_edit.extraSelections()
        }
        assert min(highlighted) == 2

        # New lines leave the view where it is
        window.text_edit.verticalScrollBar().setValue(100)
        buffer.log('Test', 'line again')
        window._update_logs()  # pyright: ignore[reportPrivateUsage]
        assert window.text_edit.verticalScrollBar().value() == 100
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_anonymizing_hides_the_user_in_shown_and_copied_paths(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fleasion_logging, 'LOGS_DIR', tmp_path)
    monkeypatch.setattr(fleasion_logging, 'LOG_FILE', tmp_path / 'fleasion.log')
    monkeypatch.setattr(anonymize, 'USER_HOME', Path('/home/kyle'))
    buffer = fleasion_logging.LogBuffer()
    monkeypatch.setattr(logs, 'log_buffer', buffer)
    for number in range(200):
        buffer.log('Test', f'/home/kyle/{number}')
    settings = config_with().settings
    window = logs.LogsWindow(settings)
    window.show()
    try:
        original = window.text_edit.toPlainText()
        assert '/home/kyle/0' in original
        scrollbar = window.text_edit.verticalScrollBar()
        scrollbar.setValue(50)

        checkbox = window._anonymize_chk  # pyright: ignore[reportPrivateUsage]
        checkbox.click()
        assert settings.anonymize_logs
        assert scrollbar.value() == 50
        buffer.log('Test', '/home/kyle/later')
        window._update_logs()  # pyright: ignore[reportPrivateUsage]
        window._copy_all()  # pyright: ignore[reportPrivateUsage]
        copied = qapp.clipboard().text()
        assert copied == window.text_edit.toPlainText()
        assert 'kyle' not in copied
        assert '/home/User/0' in copied
        assert copied.endswith('/home/User/later')

        checkbox.click()
        assert window.text_edit.toPlainText().startswith(original)
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()
