"""Turning autostart off keeps Fleasion open, and its entries survive unusual paths."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleasion.proxy.system import host_os
from fleasion.utils.integration import autostart

# pyright: reportPrivateUsage=false


#
# macOS
#


def test_turning_off_macos_autostart_never_stops_the_running_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = tmp_path / 'com.fleasion.autostart.plist'
    agent.write_bytes(b'plist')
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

    monkeypatch.setattr(autostart.sys, 'platform', 'darwin')
    monkeypatch.setattr(autostart, 'LAUNCH_AGENT_PATH', agent)
    monkeypatch.setattr(autostart.subprocess, 'run', run)

    assert autostart.sync_autostart(enabled=False, config_dir=tmp_path)

    # Fleasion is the agent's own process when it was started at login
    assert commands == []
    assert not agent.exists()


#
# Windows
#


@pytest.mark.parametrize('elevated', [True, False])
def test_windows_task_file_is_written_to_the_matching_temp_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, elevated: bool
) -> None:
    system_temp = tmp_path / 'system'
    user_temp = tmp_path / 'user'
    system_temp.mkdir()
    user_temp.mkdir()
    task_files: list[Path] = []

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        if '/XML' in command:
            task_file = Path(command[command.index('/XML') + 1])
            assert 'OriginalUser' in task_file.read_text(encoding='utf-16')
            task_files.append(task_file)
        return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

    monkeypatch.setattr(autostart.sys, 'platform', 'win32')
    monkeypatch.setattr(autostart.tempfile, 'tempdir', str(user_temp))
    monkeypatch.setattr(autostart.subprocess, 'run', run)
    monkeypatch.setattr(host_os, 'SYSTEM_TEMP_DIR', system_temp)
    monkeypatch.setattr(host_os, 'is_admin', lambda: elevated)

    assert autostart._create_task(
        {'mode': 'exe', 'path': r'C:\Fleasion\Fleasion.exe', '_fmt': 9},
        windows_user_id=r'Desktop\OriginalUser',
    )

    assert [path.parent for path in task_files] == [system_temp if elevated else user_temp]
    assert list(system_temp.iterdir()) == []
    assert list(user_temp.iterdir()) == []


#
# Linux
#


def _parse_exec(value: str) -> list[str]:
    """Split an Exec value the way a desktop does: string escapes, then quotes, then fields."""
    text = value.replace('\\\\', '\\')
    words: list[str] = []
    word = ''
    quoted = False
    started = False
    characters = iter(text)
    for character in characters:
        if character == '"':
            quoted = not quoted
            started = True
        elif quoted and character == '\\':
            word += next(characters)
        elif quoted:
            assert character not in '`$', f'{character} must be escaped inside quotes'
            word += character
        elif character == ' ':
            if started:
                words.append(word)
            word, started = '', False
        else:
            assert character not in '\t\n\'\\><~|&;$*?#()`', f'{character} must be quoted'
            word += character
            started = True
    assert not quoted
    if started:
        words.append(word)

    assert all('%' not in word.replace('%%', '') for word in words)
    return [word.replace('%%', '%') for word in words]


@pytest.mark.skipif(sys.platform == 'win32', reason='Linux desktop entry paths')
@pytest.mark.parametrize('mode', ['linux-launcher', 'exe', 'python'])
@pytest.mark.parametrize(
    'folder',
    ['plain', 'two words', "it's", 'cash $HOME', 'tick `id`', '100%u', 'quo"te', 'back\\slash'],
)
def test_linux_entry_starts_the_right_program_from_any_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, folder: str, mode: str
) -> None:
    entry = tmp_path / 'autostart' / 'fleasion.desktop'
    program = tmp_path / folder / 'fleasion'
    monkeypatch.setattr(autostart.sys, 'platform', 'linux')
    monkeypatch.setattr(autostart, 'LINUX_AUTOSTART_PATH', entry)

    info: autostart.LaunchInfo = {'mode': mode, 'path': str(program), '_fmt': 9}
    arguments = ['--no-dashboard']
    if mode == 'python':
        info['project'] = str(program.parent)
        arguments = ['-m', 'fleasion', '--no-dashboard']
    assert autostart._create_task(info)

    lines = entry.read_text(encoding='utf-8').splitlines()
    values = dict(line.split('=', 1) for line in lines if '=' in line)
    assert _parse_exec(values['Exec']) == [str(program), *arguments]
    assert values['Path'].replace('\\\\', '\\') == str(program.parent)
