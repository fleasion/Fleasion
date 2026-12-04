"""macOS Rosemary update prompts never install without explicit user consent."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from fleasion.gui import macos_rosemary_updates as ui
from fleasion.utils import macos_rosemary_installer as installer
from fleasion.utils import macos_rosemary_updates as updates

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture(scope='module')
def app() -> QApplication:
    return cast('QApplication', QApplication.instance() or QApplication([]))


@pytest.fixture
def candidate() -> updates.VerifiedUpdate:
    pin = installer.PinnedBuild(
        'b' * 40, 'b' * 40, 'fleasion-rosemary-' + 'b' * 12,
        {'arm64': 'a' * 64, 'x86_64': 'a' * 64},
        {'arm64': 'b' * 64, 'x86_64': 'b' * 64},
    )
    return updates.VerifiedUpdate(1001, pin, b'pretend-signed-document')


@pytest.mark.parametrize('accept', [False, True])
def test_update_prompt_only_installs_on_explicit_consent(
    app: QApplication, candidate: updates.VerifiedUpdate, monkeypatch: pytest.MonkeyPatch,
    accept: bool,
) -> None:
    parent = QWidget()
    checker = ui.RosemaryUpdateChecker(parent)
    proposed: list[updates.VerifiedUpdate] = []
    monkeypatch.setattr(ui.macos_rosemary_updates, 'available_update', lambda _v: True)
    monkeypatch.setattr(ui.macos_rosemary_updates, 'selected_build', lambda: installer.PINNED_BUILD)
    monkeypatch.setattr(ui, 'active_session', lambda: None)
    monkeypatch.setattr(checker, '_start_install', lambda latest: proposed.append(latest))

    def simulate_click(dialog: QMessageBox) -> int:
        role = (
            QMessageBox.ButtonRole.AcceptRole if accept else QMessageBox.ButtonRole.RejectRole
        )
        button = next(b for b in dialog.buttons() if dialog.buttonRole(b) == role)
        button.click()
        return 0

    monkeypatch.setattr(QMessageBox, 'exec', simulate_click)
    checker._on_found(candidate)
    app.processEvents()
    assert proposed == ([candidate] if accept else [])
    assert checker._candidate is None
    parent.close()


def test_update_reminder_never_interrupts_live_managed_roblox(
    app: QApplication, candidate: updates.VerifiedUpdate, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = QWidget()
    checker = ui.RosemaryUpdateChecker(parent)
    monkeypatch.setattr(ui.macos_rosemary_updates, 'available_update', lambda _v: True)
    monkeypatch.setattr(ui, 'active_session', lambda: object())
    monkeypatch.setattr(QMessageBox, 'exec', lambda _self: pytest.fail('unexpected popup'))
    checker._on_found(candidate)
    app.processEvents()
    assert checker._candidate is None
    parent.close()


def test_install_worker_activates_only_after_verified_install(
    app: QApplication, candidate: updates.VerifiedUpdate, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = QWidget()
    checker = ui.RosemaryUpdateChecker(parent)
    events: list[str] = []
    monkeypatch.setattr(
        ui.macos_rosemary_installer, 'install_pinned_runtime',
        lambda pin: events.append('download'),
    )
    monkeypatch.setattr(
        ui.macos_rosemary_updates, 'select_installed_update',
        lambda latest: events.append('activate'),
    )
    monkeypatch.setattr(QMessageBox, 'information', lambda *_a: events.append('success'))
    checker._install_worker(candidate)
    app.processEvents()
    assert events == ['download', 'activate', 'success']
    parent.close()


def test_failed_install_never_activates_selected_runtime(
    app: QApplication, candidate: updates.VerifiedUpdate, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = QWidget()
    checker = ui.RosemaryUpdateChecker(parent)
    events: list[str] = []

    def fail_download(_pin: installer.PinnedBuild) -> None:
        raise installer.PinnedRuntimeError('bad archive')

    monkeypatch.setattr(ui.macos_rosemary_installer, 'install_pinned_runtime', fail_download)
    monkeypatch.setattr(
        ui.macos_rosemary_updates, 'select_installed_update',
        lambda _latest: pytest.fail('should not activate'),
    )
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_a: events.append('failure'))
    checker._install_worker(candidate)
    app.processEvents()
    assert events == ['failure']
    parent.close()
