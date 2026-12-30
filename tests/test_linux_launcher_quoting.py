"""The installed Linux launcher works from any home path."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from fleasion.utils.linux import desktop as platform_linux
from tests.desktop_entries import UNUSUAL_FOLDERS, read_entry, split_exec

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='Linux-only desktop integration')


def _missing(_name: str) -> None:
    return None


@pytest.mark.parametrize('folder', UNUSUAL_FOLDERS)
def test_installed_launcher_keeps_unusual_home_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    home = tmp_path / folder
    launcher = home / '.local/bin/fleasion-launch'
    desktop = home / '.local/share/applications/fleasion.desktop'
    icon = home / 'icon.ico'
    program = home / 'program'
    output = tmp_path / 'output'
    home.mkdir()
    program.write_text(f'#!/bin/sh\nprintf %s "$FLEASION_USER_HOME" > {output}\n')
    program.chmod(0o755)

    monkeypatch.setattr(platform_linux, 'USER_HOME', home)
    monkeypatch.setattr(platform_linux, 'LINUX_APPLICATIONS_DIR', desktop.parent)
    monkeypatch.setattr(platform_linux, 'LINUX_DESKTOP_ENTRY_PATH', desktop)
    monkeypatch.setattr(platform_linux, 'LINUX_LAUNCHER_PATH', launcher)
    monkeypatch.setattr(platform_linux, 'LINUX_DEPRECATED_DESKTOP_ENTRY_PATHS', ())
    monkeypatch.setattr(platform_linux, '_copy_linux_app_payload', lambda: (program, icon))
    monkeypatch.setattr(platform_linux.shutil, 'which', _missing)
    platform_linux.install_desktop_entries()

    # The script passes the home folder on exactly as it is
    subprocess.run([str(launcher)], check=True, timeout=10)
    assert output.read_text() == str(home)

    values = read_entry(desktop)
    assert split_exec(values['Exec']) == [str(launcher)]
    assert values['Icon'] == str(icon)
