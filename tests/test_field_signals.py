from __future__ import annotations

import os
import threading
import time
from typing import Any

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from pydantic import field_validator
from PySide6.QtWidgets import QApplication

from fleasion.config.settings import Layout, Settings


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def test_a_setting_signals_only_when_its_stored_value_changes() -> None:
    settings = Settings(close_to_tray=True)
    fired: list[str] = []
    settings.events['close_to_tray'].connect(lambda: fired.append('close_to_tray'))
    settings.events.changed.connect(fired.append)

    settings.close_to_tray = True
    assert fired == []

    settings.close_to_tray = False
    assert fired == ['close_to_tray', 'close_to_tray']


def test_signals_compare_the_validated_value_not_the_assigned_one() -> None:
    layout = Layout(replacer_column_widths={'name': 100})
    changed: list[str] = []
    layout.events.changed.connect(changed.append)

    # Validation drops the flag-like width, which really changes what's stored
    layout.replacer_column_widths = {'name': True}
    assert layout.replacer_column_widths == {}
    assert changed == ['replacer_column_widths']

    # The same value written another way changes nothing
    layout.replacer_column_widths = {}
    assert changed == ['replacer_column_widths']


def test_settings_assigned_on_two_threads_at_once_both_stick() -> None:
    class SlowLanguage(Settings):
        @field_validator('language', mode='after')
        @classmethod
        def _slowly(cls, value: Any) -> Any:
            time.sleep(0.2)
            return value

    settings = SlowLanguage()
    worker = threading.Thread(target=lambda: setattr(settings, 'language', 'de'))
    worker.start()
    time.sleep(0.05)
    settings.always_on_top = True
    worker.join()

    assert settings.language == 'de'
    assert settings.always_on_top is True


def test_a_change_on_another_thread_reaches_handlers_on_the_gui_thread(
    app: QApplication,
) -> None:
    settings = Settings(always_on_top=False)
    threads: list[str] = []
    settings.events['always_on_top'].connect(
        lambda: threads.append(threading.current_thread().name)
    )

    worker = threading.Thread(target=lambda: setattr(settings, 'always_on_top', True))
    worker.start()
    worker.join()
    assert threads == []

    app.processEvents()
    assert threads == [threading.main_thread().name]


def test_sections_compare_by_their_settings_alone() -> None:
    assert Settings() == Settings()
    assert Settings(always_on_top=True) != Settings(always_on_top=False)
    assert Settings() != Layout()


def test_unknown_setting_names_are_refused() -> None:
    with pytest.raises(KeyError, match='no_such_setting'):
        Settings().events['no_such_setting']
