"""Effects of settings that the old manager handled and their new owners must keep."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from fleasion.app.cli import parse_application_args
from fleasion.app.dialogs import auth as auth_dialogs, startup
from fleasion.app.tray import SystemTray
from fleasion.config.types import ProxyMode
from fleasion.gui import settings_tab as settings_tab_module
from fleasion.gui.collapsible_section import CollapsibleSection
from fleasion.gui.settings_tab import SettingsTab
from fleasion.localization import tr
from fleasion.proxy.addons.texture_stripper.routes import RouteAction
from fleasion.proxy.addons.texture_stripper.stripper import TextureStripper
from fleasion.proxy.master import ProxyMaster
from fleasion.proxy.replacement_index import ReplacementIndex
from fleasion.utils.integration import autostart
from fleasion.utils.roblox import auth as roblox_auth
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from fleasion.proxy.runtime.env_lifecycle import EnvProxyLifecycleController


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


#
# Tray exit
#


class _Lifecycle:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def preserve_owned_player_for_restart(self) -> None:
        self.calls.append('preserve')

    def close_owned_player_for_exit(self) -> None:
        self.calls.append('close')

    def cancel(self) -> None:
        self.calls.append('cancel')


@pytest.mark.parametrize(
    'close_on_exit,force,expected',
    [(False, False, 'cancel'), (True, False, 'close'), (False, True, 'close')],
)
def test_tray_exit_follows_the_close_roblox_setting(
    close_on_exit: bool, force: bool, expected: str
) -> None:
    tray = SystemTray.__new__(SystemTray)
    tray.app_config = config_with(close_env_proxy_roblox_on_exit=close_on_exit)
    tray.custom_fflag_hotkeys = None
    lifecycle = _Lifecycle()

    tray._cleanup_exit_lifecycle(  # pyright: ignore[reportPrivateUsage]
        cast('EnvProxyLifecycleController', lifecycle),
        preserve_roblox=False,
        force_close_roblox=force,
    )
    assert lifecycle.calls == [expected]


#
# Auto Replace rules
#


def test_editing_an_auto_replace_rule_is_saved() -> None:
    config = config_with(auto_replace_rules=[{'enabled': True, 'match': 'old'}])
    master = cast('ProxyMaster', SimpleNamespace(settings=config.settings, _proxy=None))
    config.file.flush()

    rules = ProxyMaster.get_auto_replace_rules(master)
    rules[0]['match'] = 'new'
    assert config.settings.auto_replace_rules[0]['match'] == 'old'

    ProxyMaster.set_auto_replace_rules(master, rules)
    assert config.file.has_pending_save
    config.file.flush()
    saved = json.loads(config.file.path.read_text())
    assert saved['auto_replace_rules'][0]['match'] == 'new'


#
# Settings tab
#


def _noop() -> None:
    pass


def test_top_buttons_open_what_the_tray_menu_does(app: QApplication) -> None:
    del app
    calls: list[str] = []
    tray = SimpleNamespace(
        proxy_master=SimpleNamespace(cache_scraper=SimpleNamespace(enabled=False)),
        show_logs=lambda: calls.append('logs'),
        show_about=lambda: calls.append('about'),
        copy_discord=lambda: calls.append('discord'),
        open_kofi=lambda: calls.append('donate'),
    )
    tab = SettingsTab(config_with(), cast('SystemTray', tray))
    try:
        buttons = {button.text(): button for button in tab.findChildren(QPushButton)}
        for key in ('logs', 'about', 'discord', 'donate'):
            buttons[tr(f'ui.tray.{key}')].click()
        assert calls == ['logs', 'about', 'discord', 'donate']
    finally:
        tab.deleteLater()


def test_proxy_section_starts_collapsed_with_its_toggle_in_the_header(app: QApplication) -> None:
    config = config_with(proxy_features_enabled=False)
    tab = SettingsTab(config)
    # Tall enough that no section is scrolled out of view
    tab.resize(1000, 3000)
    tab.show()
    app.processEvents()
    try:
        toggle = tab._proxy_features_chk  # pyright: ignore[reportPrivateUsage]
        combo = tab._proxy_mode_combo  # pyright: ignore[reportPrivateUsage]
        assert not toggle.visibleRegion().isEmpty()
        assert combo.visibleRegion().isEmpty()

        section = next(
            section
            for section in tab.findChildren(CollapsibleSection)
            if section.isAncestorOf(toggle)
        )
        section.toggle()
        QTest.qWait(1000)
        assert not combo.visibleRegion().isEmpty()

        toggle.click()
        assert config.settings.proxy_features_enabled
    finally:
        tab.close()
        tab.deleteLater()


def test_saving_a_proxy_port_keeps_a_username_being_typed(app: QApplication) -> None:
    del app
    config = config_with(upstream_http_connect_username='saved')
    tab = SettingsTab(config)
    try:
        user = tab._http_proxy_user  # pyright: ignore[reportPrivateUsage]
        port = tab._http_proxy_port  # pyright: ignore[reportPrivateUsage]
        user.setText('still typing')
        port.setValue(8080)

        assert config.settings.upstream_http_connect_port == 8080
        assert user.text() == 'still typing'
    finally:
        tab.deleteLater()


def test_failed_hosts_switch_puts_the_mode_combo_back(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    del app
    config = config_with(proxy_mode=ProxyMode.ENV, proxy_features_enabled=True, run_on_boot=False)
    tray = SimpleNamespace(
        proxy_master=SimpleNamespace(
            can_live_switch_to_hosts=lambda: False, cache_scraper=SimpleNamespace(enabled=False)
        ),
        restart_fleasion=lambda: False,
        show_logs=_noop,
        show_about=_noop,
        copy_discord=_noop,
        open_kofi=_noop,
        notify_proxy_mode_changed=lambda: pytest.fail('a failed switch must not be announced'),
    )

    def ignore_warning(*_args: object) -> None:
        return None

    monkeypatch.setattr(settings_tab_module.QMessageBox, 'warning', ignore_warning)
    tab = SettingsTab(config, cast('SystemTray', tray))
    try:
        combo = tab._proxy_mode_combo  # pyright: ignore[reportPrivateUsage]
        combo.setCurrentIndex(combo.findData(ProxyMode.HOSTS))
        combo.activated.emit(combo.currentIndex())

        assert config.settings.proxy_mode is ProxyMode.ENV
        assert combo.currentData() == ProxyMode.ENV
    finally:
        tab.deleteLater()


#
# Choices other processes and modules read from the file
#


def test_choosing_a_macos_sign_in_source_writes_it_before_waking_waiters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = config_with()
    seen_on_disk: list[str] = []

    def notify() -> None:
        seen_on_disk.append(json.loads(config.file.path.read_text())['macos_auth_source'])

    monkeypatch.setattr(roblox_auth, 'notify_auth_source_changed', notify)
    auth_dialogs.set_macos_auth_source(config, 'Chrome')
    auth_dialogs.set_macos_auth_source(config, 'not a browser')

    assert seen_on_disk == ['Chrome', '']


def test_autostart_repair_is_told_the_proxy_mode_in_use(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    del app
    launched: list[str] = []

    def accept_repair(dialog: QMessageBox) -> int:
        for button in dialog.buttons():
            if dialog.buttonRole(button) is QMessageBox.ButtonRole.AcceptRole:
                button.click()
        return 0

    def relaunch(*, extra_args: str, **_kwargs: object) -> bool:
        launched.append(extra_args)
        return True

    monkeypatch.setattr(startup.sys, 'platform', 'win32')

    def no_hint(_mode: object) -> str:
        return ''

    def no_window(_parent: object) -> int:
        return 0

    monkeypatch.setattr(autostart, 'windows_autostart_privilege_hint', no_hint)
    monkeypatch.setattr(QMessageBox, 'exec', accept_repair)
    monkeypatch.setattr(startup, 'relaunch_as_admin', relaunch)
    monkeypatch.setattr(startup, 'window_handle', no_window)

    startup.show_run_on_boot_failure(None, ProxyMode.ENV)

    assert launched == ['--repair-autostart --autostart-proxy-mode env']
    args = parse_application_args(launched[0].split())
    assert args.repair_autostart
    assert args.autostart_proxy_mode is ProxyMode.ENV


#
# Proxy routes
#


def test_a_direct_route_reset_mid_request_is_not_brought_back() -> None:
    config = config_with()
    stripper = TextureStripper(ReplacementIndex(config.profiles))
    generation = stripper.route_generation()

    # The config is disabled while the response is on its way
    stripper.reset_routes('config disabled')

    location, body = stripper.rewrite_direct_asset_response(
        '/v1/asset?id=9',
        (RouteAction.LOCAL, '/replacement.png'),
        'https://c0.rbxcdn.com/original',
        b'',
        generation,
    )
    assert (location, body) == (None, None)
