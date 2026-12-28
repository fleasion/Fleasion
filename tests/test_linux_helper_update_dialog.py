"""Asking whether an installed Linux proxy helper of another version may be replaced."""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
pytest.importorskip('pwd', reason='The Linux helper needs the POSIX pwd module')

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from fleasion.app.dialogs import startup
from fleasion.localization import tr
from fleasion.utils.linux import proxy_helper

if TYPE_CHECKING:
    from pathlib import Path

_TIMEOUT = 5.0


class _Helper:
    """An installed helper, and the answer a user gives when asked to update it."""

    def __init__(self) -> None:
        self.outdated = True
        self.answer = 'app.linux_proxy_helper.update_now'
        self.questions: list[str] = []
        self.installing = threading.Event()

    def install(self) -> bool:
        self.installing.set()
        return True

    def offer_update(self) -> None:
        QTimer.singleShot(0, self._answer)
        startup.offer_linux_helper_update()
        QApplication.processEvents()

    def _answer(self) -> None:
        prompt = QApplication.activeModalWidget()
        if not isinstance(prompt, QMessageBox):
            return
        self.questions.append(prompt.text())
        if not self.answer:
            prompt.close()
            return
        [button] = [each for each in prompt.buttons() if each.text() == tr(self.answer)]
        button.click()


@pytest.fixture
def helper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Helper:
    if QApplication.instance() is None:
        QApplication([])
    helper = _Helper()
    monkeypatch.setattr(proxy_helper, 'HELPER_UPDATE_DECLINED_FILE', tmp_path / 'declined')
    monkeypatch.setattr(proxy_helper, 'installed_helper_needs_update', lambda: helper.outdated)
    monkeypatch.setattr(proxy_helper, 'ensure_privileged_helper_installed', helper.install)
    return helper


def test_accepting_the_update_installs_the_helper(helper: _Helper) -> None:
    helper.offer_update()

    assert helper.installing.wait(_TIMEOUT)
    assert helper.questions == [tr('app.linux_proxy_helper.update_message')]


@pytest.mark.parametrize('answer', ['app.not_now', ''])
def test_a_declined_update_is_not_offered_again(helper: _Helper, answer: str) -> None:
    helper.answer = answer
    helper.offer_update()
    helper.offer_update()

    assert len(helper.questions) == 1
    assert not helper.installing.is_set()


def test_nothing_is_asked_while_the_helper_needs_no_update(helper: _Helper) -> None:
    helper.outdated = False
    helper.offer_update()

    assert helper.questions == []
    assert not helper.installing.is_set()
