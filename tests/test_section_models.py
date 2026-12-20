from __future__ import annotations

import gc
import os
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import shiboken6
from pydantic import field_validator
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from fleasion.config import models
from fleasion.config.settings import Layout, Settings, SpooferChoices
from fleasion.config.settings_file import SettingsFile


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def test_changed_fires_only_when_the_stored_value_changes() -> None:
    settings = Settings(close_to_tray=True)
    fired: list[str] = []
    _subscription = settings.on_change(None, fired.append)

    settings.close_to_tray = True
    assert fired == []

    settings.close_to_tray = False
    assert fired == ['close_to_tray']


def test_changed_compares_the_validated_value_not_the_assigned_one() -> None:
    layout = Layout(replacer_column_widths={'name': 100})
    changed: list[str] = []
    _subscription = layout.on_change(None, changed.append)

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


def test_follow_runs_only_for_its_own_fields(app: QApplication) -> None:
    settings = Settings()
    owner = QObject()
    ran: list[bool] = []
    settings.follow(owner, 'close_to_tray', 'always_on_top', slot=lambda: ran.append(True))

    settings.language = 'de'
    assert ran == []

    settings.always_on_top = not settings.always_on_top
    assert ran == [True]


def test_follow_refuses_unknown_and_missing_fields() -> None:
    with pytest.raises(KeyError, match='no_such_setting'):
        Settings().follow(None, 'no_such_setting', slot=lambda: None)
    with pytest.raises(TypeError):
        Settings().follow(None, slot=lambda: None)


def test_a_change_on_another_thread_runs_the_slot_on_the_gui_thread(
    app: QApplication,
) -> None:
    settings = Settings(always_on_top=False)
    owner = QObject()
    threads: list[str] = []
    settings.follow(
        owner, 'always_on_top', slot=lambda: threads.append(threading.current_thread().name)
    )

    worker = threading.Thread(target=lambda: setattr(settings, 'always_on_top', True))
    worker.start()
    worker.join()
    assert threads == []

    app.processEvents()
    assert threads == [threading.main_thread().name]


def test_a_queued_change_never_reaches_a_destroyed_owner(app: QApplication) -> None:
    settings = Settings(always_on_top=False)
    owner = QObject()
    ran: list[bool] = []
    settings.follow(owner, 'always_on_top', slot=lambda: ran.append(True))

    worker = threading.Thread(target=lambda: setattr(settings, 'always_on_top', True))
    worker.start()
    worker.join()
    shiboken6.delete(owner)
    app.processEvents()

    assert ran == []


def test_an_ownerless_subscription_ends_with_whoever_holds_it(app: QApplication) -> None:
    settings = Settings(always_on_top=False)
    calls: list[bool] = []

    class Holder:
        def __init__(self) -> None:
            self.subscription = settings.follow(None, 'always_on_top', slot=self.run)

        def run(self) -> None:
            calls.append(True)

    holder = Holder()
    alive = weakref.ref(holder)
    del holder
    gc.collect()
    assert alive() is None

    settings.always_on_top = True
    app.processEvents()
    assert calls == []


def test_cancel_stops_a_subscription(app: QApplication) -> None:
    settings = Settings(always_on_top=False)
    ran: list[bool] = []
    subscription = settings.follow(None, 'always_on_top', slot=lambda: ran.append(True))
    subscription.cancel()

    settings.always_on_top = True
    app.processEvents()
    assert ran == []


def test_record_replace_validates_and_keeps_extras() -> None:
    choices = SpooferChoices.model_validate({'self_name': 'a', 'from_newer_build': 1})
    changed = choices.replace(self_name='b')
    assert changed.self_name == 'b'
    assert changed.model_extra == {'from_newer_build': 1}


def test_sections_compare_by_their_settings_alone() -> None:
    assert Settings() == Settings()
    assert Settings(always_on_top=True) != Settings(always_on_top=False)
    assert Settings() != Layout()


_RESTYLE_AFTER_DROPPING_BOUND_CONTROLS = """
from PySide6.QtWidgets import QApplication, QCheckBox

from fleasion.config.settings import Settings
from fleasion.gui.bindings import bind_check
from fleasion.gui.theme import ThemeManager

app = QApplication([])
settings = Settings()


def drop_bound_controls() -> None:
    for _ in range(20):
        bind_check(QCheckBox(), settings, 'always_on_top')


drop_bound_controls()
ThemeManager.apply_theme('Light')
ThemeManager.apply_theme('Dark')
"""


def test_restyling_after_dropping_controls_that_follow_a_setting_never_crashes() -> None:
    """A control's slot refers to the control, which must not make a cycle the collector breaks.

    A crash ends the process, so this runs in a fresh one.
    """
    result = subprocess.run(
        [sys.executable, '-c', _RESTYLE_AFTER_DROPPING_BOUND_CONTROLS],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]


def test_upstream_proxy_keys_load_and_save_with_the_same_values() -> None:
    stored = {
        'upstream_http_connect_host': ' proxy.local ',
        'upstream_http_connect_port': 8080,
        'upstream_http_connect_username': 'me',
        'upstream_http_connect_password': 'secret',
        'upstream_socks5_host': 'socks.local',
        'upstream_socks5_port': 1080,
    }
    settings = Settings.model_validate(stored)
    assert settings.upstream_http_connect_host == 'proxy.local'
    assert settings.upstream_socks5_port == 1080

    dumped = settings.model_dump(mode='json')
    assert {key: dumped[key] for key in stored} == {
        **stored,
        'upstream_http_connect_host': 'proxy.local',
    }
    assert 'http_connect' not in dumped
    assert 'socks5' not in dumped


def test_upstream_passwords_stay_out_of_the_repr() -> None:
    settings = Settings(upstream_http_connect_password='secret', upstream_socks5_password='hush')
    assert 'secret' not in repr(settings)
    assert 'hush' not in repr(settings)


def test_sections_and_settings_files_own_no_qt_objects(tmp_path: Path) -> None:
    """The collector frees these on whatever thread runs it, which a Qt object can't survive."""
    file = SettingsFile(tmp_path / 'settings.json')
    _subscription = file.settings.follow(None, 'always_on_top', slot=lambda: None)
    owned = [
        *vars(file).values(),
        *(value for section in (file.settings, file.layout, file.state)
          for value in (section.__pydantic_private__ or {}).values()),
    ]
    assert not [value for value in owned if isinstance(value, QObject)]


def _connections() -> int:
    return models._CHANGES.receivers(models._CHANGED)  # pyright: ignore[reportPrivateUsage]


def test_a_dropped_ownerless_subscription_leaves_no_connection(app: QApplication) -> None:
    settings = Settings()
    # Count from a baseline with earlier tests' dropped subscriptions already gone
    gc.collect()
    before = _connections()
    subscription = settings.follow(None, 'always_on_top', slot=lambda: None)
    assert _connections() == before + 1

    del subscription
    gc.collect()
    assert _connections() == before


_IMPORT_ON_A_WORKER_THREAD = """
import threading

from PySide6.QtWidgets import QApplication

app = QApplication([])


def load() -> None:
    import fleasion.config.settings_file  # noqa: F401


worker = threading.Thread(target=load)
worker.start()
worker.join()

from fleasion.config import models, settings_file
from fleasion.config.settings import Settings

assert models._CHANGES.thread() is app.thread()
assert settings_file._SAVE_REQUESTS.thread() is app.thread()
settings = Settings(always_on_top=False)
ran = []
subscription = settings.follow(None, 'always_on_top', slot=lambda: ran.append(True))
settings.always_on_top = True
app.processEvents()
assert ran == [True], ran
"""


def test_importing_on_a_worker_thread_still_runs_ownerless_slots_on_the_app_thread() -> None:
    """A thread that ends takes its event loop with it, so nothing may be left on it.

    The import has to come first in the process, so this runs in a fresh one.
    """
    result = subprocess.run(
        [sys.executable, '-c', _IMPORT_ON_A_WORKER_THREAD],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
