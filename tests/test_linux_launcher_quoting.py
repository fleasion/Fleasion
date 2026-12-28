"""The installed Linux launcher works from any home path, and link secrets stay out of the log."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from fleasion.utils.linux import desktop as platform_linux

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='Linux-only desktop integration')


def _missing(_name: str) -> None:
    return None


@pytest.mark.parametrize(
    'folder',
    ['plain', 'two words', "it's", 'cash $HOME', 'tick `id`', '100%u', 'quo"te', 'back\\slash'],
)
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

    # Values are unescaped first, then field codes are expanded and quotes removed
    values = dict(
        line.split('=', 1) for line in desktop.read_text().splitlines() if '=' in line
    )
    command = values['Exec'].replace('\\\\', '\\')
    if command.startswith('"'):
        assert command.endswith('"')
        command = command[1:-1]
        for character in ('"', '`', '$'):
            assert character not in command.replace(f'\\{character}', '')
            command = command.replace(f'\\{character}', character)
        command = command.replace('\\\\', '\\')
    else:
        assert not set(command) & set(' \'"\\$`')
    assert '%' not in command.replace('%%', '')
    assert command.replace('%%', '%') == str(launcher)
    assert values['Icon'].replace('\\\\', '\\') == str(icon)


@pytest.mark.parametrize(
    'target',
    [
        'roblox://experiences/start?placeId=1&linkCode=synthetic-secret',
        'ROBLOX://experiences/start?placeId=1&accessCode=synthetic-secret',
        'Roblox-Player:1+gameinfo:synthetic-secret',
        'HTTPS://www.roblox.com/games/1?privateServerLinkCode=synthetic-secret',
    ],
)
def test_failed_launch_never_logs_a_private_server_code(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    logs: list[str] = []
    monkeypatch.setattr(platform_linux, 'get_selected_linux_client_installation', lambda: None)
    monkeypatch.setattr(platform_linux.shutil, 'which', _missing)

    def log(_category: str, message: str) -> None:
        logs.append(message)

    monkeypatch.setattr(platform_linux.log_buffer, 'log', log)
    assert not platform_linux.launch_as_standard_user(target)
    assert logs
    assert 'synthetic-secret' not in ''.join(logs)
