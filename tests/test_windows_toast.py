"""Windows notifications carry any text, and report failures instead of hiding them."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import cast
from xml.etree import ElementTree as ET

import pytest

from fleasion.app import tray as tray_module
from fleasion.app.tray import SystemTray
from fleasion.utils.windows.toast import toast_xml


def test_toast_keeps_special_characters_and_the_icon() -> None:
    icon = cast('Path', PureWindowsPath(r'C:\Users\A & B\icon.ico'))
    toast = ET.fromstring(toast_xml('Fleasion <3', 'Läuft & "wartet" 你好 {x}', icon))
    assert [text.text for text in toast.iter('text')] == [
        'Fleasion <3',
        'Läuft & "wartet" 你好 {x}',
    ]
    image = toast.find('visual/binding/image')
    assert image is not None
    assert image.get('src') == str(icon)
    assert image.get('placement') == 'appLogoOverride'
    audio = toast.find('audio')
    assert audio is not None
    assert audio.get('silent') == 'true'
    assert toast.get('duration') == 'short'


def test_toast_without_an_icon_has_no_image() -> None:
    assert '<image' not in toast_xml('Title', 'Message', None)


@pytest.mark.parametrize('error', [None, OSError('refused'), ImportError('blocked')])
def test_failed_toast_is_logged_and_reported(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None
) -> None:
    shown: list[tuple[object, ...]] = []
    logged: list[str] = []

    def show(*args: object) -> None:
        if error is not None:
            raise error
        shown.append(args)

    def log(_category: str, message: str) -> None:
        logged.append(message)

    monkeypatch.setitem(tray_module.__dict__, 'show_toast', show)
    monkeypatch.setattr(tray_module.log_buffer, 'log', log)
    tray = cast('SystemTray', SimpleNamespace(_ensure_notification_app_id=lambda: 'App'))
    result = SystemTray._show_windows_notification(tray, 'Title', 'Text', None)  # pyright: ignore[reportPrivateUsage]
    assert result is (error is None)
    assert shown == ([('App', 'Title', 'Text', None)] if error is None else [])
    assert len(logged) == (0 if error is None else 1)
