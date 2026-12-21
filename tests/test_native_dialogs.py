"""Check that Linux asks Qt for the desktop portal's file dialogs, and only Linux."""

from __future__ import annotations

import sys

import pytest

from fleasion.app.native_dialogs import application_arguments


def test_linux_selects_the_portal_theme(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'platform', 'linux')
    argv = ['fleasion', '--no-dashboard']

    assert application_arguments(argv) == [*argv, '-platformtheme', 'xdgdesktopportal']
    assert argv == ['fleasion', '--no-dashboard']


@pytest.mark.parametrize('platform', ['win32', 'darwin'])
def test_other_platforms_keep_their_arguments(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(sys, 'platform', platform)

    assert application_arguments(['fleasion']) == ['fleasion']
