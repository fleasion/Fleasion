"""A manual upstream proxy is kept while its address is usable, with or without a login."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.app.dialogs.proxy import manual_upstream_unusable
from fleasion.config.types import UpstreamMode
from fleasion.gui.settings_tab import SettingsTab
from fleasion.proxy.startup.upstream_setup import (
    is_proxy_address,
    manual_http_proxy,
    manual_socks5_proxy,
)
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QLineEdit, QSpinBox

_FIELDS = {
    UpstreamMode.HTTP_CONNECT: 'upstream_http_connect',
    UpstreamMode.SOCKS5: 'upstream_socks5',
}
_WIDGETS = {UpstreamMode.HTTP_CONNECT: '_http_proxy', UpstreamMode.SOCKS5: '_socks5'}

_CASES = [
    # Host, port, username, password, kept
    ('proxy.local', 8080, '', '', True),
    ('proxy.local', 8080, 'user', '', True),
    ('proxy.local', 8080, '', 'secret', True),
    ('proxy.local', 8080, 'user', 'secret', True),
    ('', 8080, 'user', 'secret', False),
    ('proxy.local', 0, 'user', 'secret', False),
    ('http://proxy.local', 8080, '', '', False),
    ('proxy.local:8080', 8080, '', '', False),
]


@pytest.mark.parametrize('mode', list(_FIELDS))
@pytest.mark.parametrize(('host', 'port', 'username', 'password', 'kept'), _CASES)
def test_only_an_unusable_address_resets_a_manual_proxy(
    mode: UpstreamMode, host: str, port: int, username: str, password: str, kept: bool
) -> None:
    field = _FIELDS[mode]
    config = config_with(
        **{
            'upstream_transport_mode': mode,
            f'{field}_host': host,
            f'{field}_port': port,
            f'{field}_username': username,
            f'{field}_password': password,
        }
    )
    settings = config.settings

    # At startup
    assert manual_upstream_unusable(settings) is not kept

    # The proxy itself agrees about what it can use
    proxy = (
        manual_http_proxy(settings)
        if mode is UpstreamMode.HTTP_CONNECT
        else manual_socks5_proxy(settings)
    )
    assert (proxy is not None) is kept

    # While editing
    app = QApplication.instance() or QApplication([])
    tab = SettingsTab(config)
    timer = cast('QTimer', vars(tab)['_manual_proxy_timer'])
    assert timer.isActive() is not kept
    timer.timeout.emit()
    assert settings.upstream_transport_mode is (mode if kept else UpstreamMode.AUTO)
    assert not timer.isActive()

    tab.deleteLater()
    app.processEvents()


@pytest.mark.parametrize('mode', list(_WIDGETS))
def test_filling_in_the_address_stops_the_reset(mode: UpstreamMode) -> None:
    app = QApplication.instance() or QApplication([])
    config = config_with(upstream_transport_mode=mode)
    tab = SettingsTab(config)
    timer = cast('QTimer', vars(tab)['_manual_proxy_timer'])
    host = cast('QLineEdit', vars(tab)[f'{_WIDGETS[mode]}_host'])
    port = cast('QSpinBox', vars(tab)[f'{_WIDGETS[mode]}_port'])
    assert timer.isActive()

    host.setText('192.168.1.5')
    host.editingFinished.emit()
    assert timer.isActive()
    port.setValue(1080)
    assert not timer.isActive()

    port.setValue(0)
    assert timer.isActive()

    tab.deleteLater()
    app.processEvents()


def test_other_modes_are_never_reset() -> None:
    for mode in set(UpstreamMode) - set(_FIELDS):
        assert not manual_upstream_unusable(config_with(upstream_transport_mode=mode).settings)


@pytest.mark.parametrize(
    'host', ['localhost', '127.0.0.1', '::1', 'fe80::1%eth0', 'my_proxy', 'b\xfccher.example.', ' a.b ']
)
def test_proxy_hosts_that_can_be_used(host: str) -> None:
    assert is_proxy_address(host, 1)
    assert is_proxy_address(host, 65535)


@pytest.mark.parametrize('port', [-1, 0, 65536])
def test_ports_out_of_range(port: int) -> None:
    assert not is_proxy_address('localhost', port)


@pytest.mark.parametrize('host', ['', ' ', 'a b', 'a/b', 'user@host', '[::1]', 'a..b', '.a', 'x' * 300])
def test_proxy_hosts_that_cannot_be_used(host: str) -> None:
    assert not is_proxy_address(host, 8080)
