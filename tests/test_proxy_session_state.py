"""Interception settings survive dashboard recreation without showing stale state."""

from __future__ import annotations

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from typing import TYPE_CHECKING, cast

from fleasion.gui.proxy_tab import ProxyTrafficTab
from fleasion.proxy.master import ProxyMaster
from fleasion.proxy.transport.intercept_scope import InterceptScope
from tests.proxy_fakes import attach_runtime

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

    from fleasion.proxy.server import FleasionProxy


class _Backend:
    def __init__(self) -> None:
        self.intercept = InterceptScope()


def test_dashboard_recreation_reflects_current_backend_intercept_all(qapp: QApplication) -> None:
    master = ProxyMaster.__new__(ProxyMaster)
    attach_runtime(master)
    setattr(master, '_env_proxy_intercept_all', False)
    setattr(master, '_env_proxy_intercept_match', '')
    backend = _Backend()
    setattr(master, '_proxy', cast('FleasionProxy', backend))

    first = ProxyTrafficTab(None, proxy_master=master)
    try:
        assert first.ui.enableCheckBox.isChecked() is False
        first.ui.enableCheckBox.setChecked(True)
        first.ui.interceptEdit.setText('assetdelivery.roblox.com')
        assert master.get_env_proxy_intercept_all() is True
        assert master.get_env_proxy_intercept_match() == 'assetdelivery.roblox.com'
        assert master.inspector.matches('assetdelivery.roblox.com', '/v1/asset')
        assert backend.intercept.all_hosts is True
    finally:
        first.close()
        first.deleteLater()
        qapp.processEvents()

    # The same app keeps ProxyMaster running while its dashboard is recreated
    second = ProxyTrafficTab(None, proxy_master=master)
    try:
        assert second.ui.enableCheckBox.isChecked() is True
        assert second.ui.interceptEdit.text() == 'assetdelivery.roblox.com'
        second.ui.enableCheckBox.setChecked(False)
        second.ui.interceptEdit.clear()
        assert master.get_env_proxy_intercept_match() == ''
        assert not master.inspector.matches('assetdelivery.roblox.com', '/v1/asset')
        assert master.get_env_proxy_intercept_all() is False
        assert backend.intercept.all_hosts is False
    finally:
        second.close()
        second.deleteLater()
        qapp.processEvents()

    third = ProxyTrafficTab(None, proxy_master=master)
    try:
        assert third.ui.enableCheckBox.isChecked() is False
        assert third.ui.interceptEdit.text() == ''
    finally:
        third.close()
        third.deleteLater()
        qapp.processEvents()
