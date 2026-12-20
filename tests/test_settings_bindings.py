from __future__ import annotations

import os
import sys
import threading
from functools import partial
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QSpinBox, QWidget

from fleasion.config.settings import Settings
from fleasion.config.types import ProxyMode
from fleasion.gui.bindings import bind_check, bind_member, bind_text, bind_value, show_choice

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    if not isinstance(instance, QApplication):
        instance = QApplication([])
    return instance


def _destroy(app: QApplication, widget: QCheckBox) -> None:
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_check_box_records_and_shows_its_setting(app: QApplication) -> None:
    del app
    settings = Settings(always_on_top=False)
    first = QCheckBox()
    second = QCheckBox()
    bind_check(first, settings, 'always_on_top')
    bind_check(second, settings, 'always_on_top')

    first.setChecked(True)
    assert settings.always_on_top
    assert second.isChecked()

    settings.always_on_top = False
    assert not first.isChecked()
    assert not second.isChecked()


def test_redrawing_a_control_does_not_record_it_again(app: QApplication) -> None:
    del app
    settings = Settings(close_to_tray=True)
    changes: list[bool] = []
    _subscription = settings.follow(
        None, 'close_to_tray', slot=lambda: changes.append(settings.close_to_tray)
    )
    control = QCheckBox()
    bind_check(control, settings, 'close_to_tray')

    settings.close_to_tray = False
    assert changes == [False]


def test_a_control_only_follows_its_own_setting(app: QApplication) -> None:
    del app
    settings = Settings()
    redraws: list[str] = []
    control = QCheckBox()
    settings.follow(control, 'show_names', slot=lambda: redraws.append('show_names'))

    settings.show_creator_id = not settings.show_creator_id
    settings.always_on_top = not settings.always_on_top
    assert redraws == []

    settings.show_names = not settings.show_names
    assert redraws == ['show_names']


def test_member_control_adds_and_removes_one_item(app: QApplication) -> None:
    del app
    settings = Settings(export_naming=['name'])
    control = QCheckBox()
    bind_member(control, settings, 'export_naming', 'hash')
    assert not control.isChecked()

    control.setChecked(True)
    assert settings.export_naming == ['name', 'hash']

    control.setChecked(False)
    assert settings.export_naming == ['name']

    settings.export_naming = ['hash', 'id']
    assert control.isChecked()


def test_spin_box_shows_the_validated_value(app: QApplication) -> None:
    del app
    settings = Settings(vpn_compat_max_cdn_connections=8)
    control = QSpinBox()
    control.setRange(1, 256)
    bind_value(control, settings, 'vpn_compat_max_cdn_connections')
    assert control.value() == 8

    control.setValue(12)
    assert settings.vpn_compat_max_cdn_connections == 12


def test_line_edit_records_when_editing_finishes_and_shows_its_setting(
    app: QApplication,
) -> None:
    del app
    settings = Settings(upstream_socks5_host='old.host')
    control = QLineEdit()
    bind_text(control, settings, 'upstream_socks5_host')
    assert control.text() == 'old.host'

    # Typing alone records nothing; finishing the edit stores the validated value
    control.setText('  new.host  ')
    assert settings.upstream_socks5_host == 'old.host'
    control.editingFinished.emit()
    assert settings.upstream_socks5_host == 'new.host'
    assert control.text() == 'new.host'

    settings.upstream_socks5_host = 'other.host'
    assert control.text() == 'other.host'


def test_finishing_an_edit_keeps_the_line_edit_undo_history(app: QApplication) -> None:
    del app
    settings = Settings(upstream_socks5_host='old.host')
    control = QLineEdit()
    bind_text(control, settings, 'upstream_socks5_host')

    control.selectAll()
    control.insert('new.host')
    control.setCursorPosition(2)
    control.editingFinished.emit()

    assert settings.upstream_socks5_host == 'new.host'
    assert control.isUndoAvailable()
    assert control.cursorPosition() == 2


def test_line_edit_refuses_a_setting_that_is_not_text(app: QApplication) -> None:
    del app
    with pytest.raises(TypeError, match='upstream_socks5_port'):
        bind_text(QLineEdit(), Settings(), 'upstream_socks5_port')


def test_combo_selects_the_stored_choice(app: QApplication) -> None:
    del app
    settings = Settings(proxy_mode=ProxyMode.HOSTS)
    control = QComboBox()
    control.addItem('Hosts', ProxyMode.HOSTS)
    control.addItem('Env', ProxyMode.ENV)
    picked: list[int] = []
    control.currentIndexChanged.connect(picked.append)
    show_choice(control, settings, 'proxy_mode')
    assert control.currentData() == ProxyMode.HOSTS

    settings.proxy_mode = ProxyMode.ENV
    assert control.currentData() == ProxyMode.ENV
    assert picked == []


def test_changes_from_worker_threads_reach_the_gui_thread(app: QApplication) -> None:
    settings = Settings(always_on_top=False)
    control = QCheckBox()
    redraw_threads: list[str] = []
    bind_check(control, settings, 'always_on_top')
    settings.follow(control, 'always_on_top', slot=lambda: redraw_threads.append(threading.current_thread().name))

    worker = threading.Thread(target=lambda: setattr(settings, 'always_on_top', True))
    worker.start()
    worker.join()
    assert not control.isChecked()

    app.processEvents()
    assert control.isChecked()
    assert redraw_threads == [threading.main_thread().name]


def test_destroyed_controls_stop_following(app: QApplication) -> None:
    settings = Settings(always_on_top=False)
    redraws: list[bool] = []
    control = QCheckBox()
    settings.follow(control, 'always_on_top', slot=lambda: redraws.append(settings.always_on_top))
    _destroy(app, control)

    settings.always_on_top = True
    assert redraws == []


class _PathRow(QWidget):
    """A widget that redraws a child editor from a method taking that editor."""

    def show_path(self, edit: QLineEdit) -> None:
        edit.setText('unused')


def test_destroying_a_widget_named_in_its_slot_is_quiet(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[BaseException] = []

    def record(
        _kind: type[BaseException], error: BaseException, _trace: TracebackType | None
    ) -> None:
        errors.append(error)

    monkeypatch.setattr(sys, 'excepthook', record)
    settings = Settings()
    row = _PathRow()
    edit = QLineEdit(row)
    settings.follow(edit, 'rosemary_app_path', slot=partial(row.show_path, edit))
    row.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()

    settings.rosemary_app_path = '/opt/rosemary'
    assert errors == []


def test_unknown_setting_is_refused(app: QApplication) -> None:
    del app
    with pytest.raises(KeyError, match='no_such_setting'):
        Settings().follow(QCheckBox(), 'no_such_setting', slot=lambda: None)


def test_redrawing_from_the_model_emits_nothing_from_the_control(app: QApplication) -> None:
    del app
    settings = Settings(close_to_tray=True)
    control = QCheckBox()
    bind_check(control, settings, 'close_to_tray')
    toggled: list[bool] = []
    control.toggled.connect(toggled.append)

    settings.close_to_tray = False
    assert not control.isChecked()
    assert toggled == []


def test_change_queued_before_the_widget_goes_is_dropped(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[BaseException] = []

    def record(_kind: type[BaseException], error: BaseException, _trace: TracebackType | None) -> None:
        errors.append(error)

    monkeypatch.setattr(sys, 'excepthook', record)
    settings = Settings(always_on_top=False)
    control = QCheckBox()
    bind_check(control, settings, 'always_on_top')

    # Queued for the GUI thread, then the widget is deleted before it runs
    worker = threading.Thread(target=lambda: setattr(settings, 'always_on_top', True))
    worker.start()
    worker.join()
    _destroy(app, control)
    app.processEvents()

    assert errors == []
    assert settings.always_on_top is True


@pytest.mark.parametrize(
    'bind,field',
    [
        (bind_check, 'audio_volume'),
        (bind_value, 'always_on_top'),
    ],
)
def test_control_refuses_a_setting_of_another_type(
    app: QApplication, bind: Callable[[QCheckBox | QSpinBox, Settings, str], None], field: str
) -> None:
    del app
    control = QSpinBox() if bind is bind_value else QCheckBox()
    with pytest.raises(TypeError, match=field):
        bind(control, Settings(), field)


def test_member_control_refuses_a_setting_that_is_not_a_list(app: QApplication) -> None:
    del app
    with pytest.raises(TypeError, match='language'):
        bind_member(QCheckBox(), Settings(), 'language', 'en')
