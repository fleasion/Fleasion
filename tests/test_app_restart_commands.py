from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from fleasion.app import elevation, restart
from fleasion.app.cli import parse_application_args

if TYPE_CHECKING:
    import pytest


def test_windows_development_restart_uses_repository_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launches: list[list[str]] = []

    def spawn(args: list[str], **_kwargs: object) -> object:
        launches.append(args)
        return object()

    def find_uv(_command: str) -> str:
        return '/tools/uv'

    monkeypatch.setattr(restart.sys, 'platform', 'win32')
    monkeypatch.setattr(restart.sys, 'frozen', False, raising=False)
    monkeypatch.setattr(restart.sys, 'argv', ['fleasion', '--no-dashboard'])
    monkeypatch.setattr(restart.shutil, 'which', find_uv)
    monkeypatch.setattr(restart.subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr(restart, 'spawn_trusted_command', spawn)

    assert restart.restart_fleasion_normally()
    project_root = Path(__file__).resolve().parents[1]
    assert launches == [
        [
            '/tools/uv',
            '--project',
            str(project_root),
            'run',
            'fleasion',
            '--no-dashboard',
            '--kill-others',
        ]
    ]
    assert (project_root / 'pyproject.toml').is_file()


def test_macos_development_elevation_uses_repository_source_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, '', '')

    def find_osascript(_command: str) -> str:
        return '/usr/bin/osascript'

    monkeypatch.setattr(elevation.sys, 'frozen', False, raising=False)
    monkeypatch.setattr(elevation.sys, 'argv', ['fleasion'])
    monkeypatch.setattr(elevation, '_resolve_executable', find_osascript)
    monkeypatch.setattr(elevation, '_run_trusted_text_command', run)

    assert elevation.relaunch_as_admin_macos(extra_args='', wait_for_completion=True)
    script = commands[0][2]
    command = json.loads(
        script.removeprefix('do shell script ').removesuffix(' with administrator privileges')
    )
    project_root = Path(__file__).resolve().parents[1]
    assert command.startswith(f'cd {shlex.quote(str(project_root))} && ')
    assert f'PYTHONPATH={shlex.quote(str(project_root / "src"))}' in command


def test_windows_restart_hands_over_every_player_the_proxy_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launches: list[list[str]] = []

    def spawn(args: list[str], **_kwargs: object) -> object:
        launches.append(args)
        return object()

    old_args = ['--preserve-env-proxy-player', '--env-proxy-player-pid=7']
    platform = SimpleNamespace(
        env_proxy_players=SimpleNamespace(running_started=lambda: [1001, 1002])
    )
    monkeypatch.setattr(restart.sys, 'platform', 'win32')
    monkeypatch.setattr(restart.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(restart.sys, 'argv', ['fleasion', *old_args])
    monkeypatch.setattr(restart.subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr(restart, 'platform_windows', platform)
    monkeypatch.setattr(restart, 'spawn_trusted_command', spawn)

    assert restart.restart_fleasion_normally(preserve_env_proxy_player=True)
    args = parse_application_args(launches[0][1:])
    assert args.preserve_env_proxy_player
    assert args.env_proxy_player_pid == [1001, 1002]
