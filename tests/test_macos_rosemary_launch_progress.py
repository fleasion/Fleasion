"""The managed Rosemary launch reports activity before the worker completes."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QProgressBar, QWidget

from fleasion.gui import macos_rosemary_launch
from fleasion.gui.macos_rosemary_dialogs import RosemaryLaunchProgressDialog
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate

if TYPE_CHECKING:
    from fleasion.config.manager import ConfigManager


@pytest.fixture(scope='module')
def app() -> QApplication:
    existing = QApplication.instance()
    return existing if isinstance(existing, QApplication) else QApplication([])


def test_launch_progress_is_noninteractive_indeterminate(app: QApplication) -> None:
    del app
    parent = QWidget()
    dialog = RosemaryLaunchProgressDialog(parent)
    assert not dialog.isModal()
    assert dialog.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert dialog.bar.minimum() == dialog.bar.maximum() == 0
    assert not dialog.bar.isTextVisible()
    assert dialog.findChildren(QDialogButtonBox) == []
    assert dialog.findChildren(QProgressBar) == [dialog.bar]
    dialog.update_status('Preparing prefix...')
    assert dialog.status.text() == 'Preparing prefix...'
    dialog.close()
    parent.close()


def test_cached_runtime_shows_launch_activity_before_thread_starts(
    monkeypatch: pytest.MonkeyPatch, app: QApplication
) -> None:
    monkeypatch.setattr(macos_rosemary_gate, 'MACOS_ROSEMARY_AVAILABLE', True)
    monkeypatch.setattr(macos_rosemary_launch, 'active_session', lambda: None)
    def installed_binary(_pin: object) -> object:
        return object()

    monkeypatch.setattr(macos_rosemary_launch, 'installed_binary', installed_binary)
    monkeypatch.setattr(macos_rosemary_launch.platform_macos, 'is_roblox_running', lambda: False)
    started: list[bool] = []
    parent = QWidget()
    parent.show()
    controller = macos_rosemary_launch.ManagedRobloxLaunch(
        parent, cast('ConfigManager', SimpleNamespace(proxy_features_enabled=False)), None
    )

    def fake_thread(**_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(start=lambda: started.append(controller._launch_dialog is not None))

    monkeypatch.setattr(macos_rosemary_launch.threading, 'Thread', fake_thread)
    controller.launch()
    app.processEvents()
    dialog = controller._launch_dialog
    assert controller.busy
    assert started == [True]
    assert dialog is not None and dialog.isVisible()
    assert controller._download_dialog is None
    controller.progress.emit('Verifying the pinned Rosemary runtime...')
    app.processEvents()
    assert dialog.status.text() == 'Verifying the pinned Rosemary runtime...'
    controller.finished.emit(True, 'Launched')
    app.processEvents()
    assert controller._launch_dialog is None
    assert not dialog.isVisible()
    assert not controller.busy
    parent.close()
