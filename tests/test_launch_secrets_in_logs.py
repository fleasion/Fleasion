"""Private server codes and launch tickets never reach fleasion.log."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from fleasion.utils.linux import desktop as platform_linux
from fleasion.utils.macos import desktop as macos
from fleasion.utils.macos.rosemary import diagnostics
from tests.windows_desktop import load_windows_desktop

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

SECRET = 'synthetic-secret'

PRIVATE_LINKS = [
    f'roblox://experiences/start?placeId=1234&linkCode={SECRET}',
    f'roblox://placeId=1234&accessCode={SECRET}',
    f'ROBLOX://experiences/start?placeId=1234&LINKCODE={SECRET}',
    'roblox-player:1+launchmode:play+placelauncherurl:https%3A%2F%2Fassetgame.roblox.com'
    f'%2Fgame%2FPlaceLauncher.ashx%3FplaceId%3D1234%26accessCode%3D{SECRET}',
]


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return load_windows_desktop(monkeypatch)


def _record(monkeypatch: pytest.MonkeyPatch, module: ModuleType) -> list[str]:
    lines: list[str] = []

    def log(_category: str, message: str) -> None:
        lines.append(message)

    monkeypatch.setattr(module.log_buffer, 'log', log)
    return lines


def _ignore(*_args: object, **_kwargs: object) -> None:
    return None


def _allow(*_args: object, **_kwargs: object) -> bool:
    return True


def _raise(error: Exception) -> Callable[..., object]:
    def fail(*_args: object, **_kwargs: object) -> object:
        raise error

    return fail


#
# Windows
#


@pytest.mark.parametrize('link', PRIVATE_LINKS)
def test_windows_logs_that_a_private_server_code_is_present_but_not_the_code(
    windows: ModuleType, monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    logs = _record(monkeypatch, windows)
    player = Path('RobloxPlayerBeta.exe')
    monkeypatch.setattr(windows, '_is_process_elevated', lambda: False)
    monkeypatch.setattr(windows, '_resolve_roblox_player_exe_for_launch', lambda: player)
    monkeypatch.setattr(windows, '_spawn_windows_process', _ignore)

    # Windows puts the target in the error when nothing can open it
    error = OSError(1155, 'No application is associated with the specified file', link)
    monkeypatch.setattr(windows, '_startfile', _raise(error))

    assert windows.launch_as_standard_user(link)

    text = '\n'.join(logs)
    assert 'Code=present' in text
    assert 'placeId=1234' in text
    assert 'No application is associated' in text
    assert SECRET not in text


@pytest.mark.parametrize('link', PRIVATE_LINKS)
def test_windows_elevated_launch_keeps_the_code_out_of_the_log(
    windows: ModuleType, monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    logs = _record(monkeypatch, windows)
    player = Path('RobloxPlayerBeta.exe')
    monkeypatch.setattr(windows, '_resolve_roblox_player_exe_for_launch', lambda: player)

    command, _folder = windows._build_launch_command(link, prefer_direct_roblox_uri=True)

    # Roblox itself still gets the whole link
    assert link in command
    assert logs
    assert SECRET not in '\n'.join(logs)


#
# macOS
#


@pytest.mark.parametrize('link', PRIVATE_LINKS)
def test_macos_launch_failure_does_not_log_the_link(
    monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    logs = _record(monkeypatch, macos)
    monkeypatch.setattr(macos, '_detached_popen', _raise(OSError(f'could not open {link}')))

    assert not macos.launch_as_standard_user(link)

    assert logs
    assert SECRET not in '\n'.join(logs)


@pytest.mark.parametrize('failure', ['stderr', 'timeout'])
def test_macos_env_proxy_relaunch_failure_does_not_log_the_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    logs = _record(monkeypatch, macos)
    app = tmp_path / 'Roblox.app'
    player = app / 'Contents' / 'MacOS' / 'RobloxPlayer'
    player.parent.mkdir(parents=True)
    player.touch()
    ticket = f'roblox-player:1+launchmode:play+gameinfo:{SECRET}'

    def run(args: list[str], *, timeout: float) -> object:
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(args, timeout)
        return SimpleNamespace(returncode=1, stdout='', stderr=f"No application can open '{ticket}'")

    monkeypatch.setattr(macos, '_run_text_command', run)
    monkeypatch.setattr(macos, '_prepare_env_proxy_relaunch', _allow)

    assert not macos.relaunch_roblox_with_proxy_env(
        'http://127.0.0.1:58443', ticket, source_exe_path=player
    )

    text = '\n'.join(logs)
    assert 'relaunch failed' in text
    assert SECRET not in text


#
# Linux
#


@pytest.mark.skipif(sys.platform == 'win32', reason='Linux clients')
@pytest.mark.parametrize(
    'link',
    [
        f'roblox://experiences/start?placeId=1&linkCode={SECRET}',
        f'ROBLOX://experiences/start?placeId=1&accessCode={SECRET}',
        f'Roblox-Player:1+gameinfo:{SECRET}',
        f'HTTPS://www.roblox.com/games/1?privateServerLinkCode={SECRET}',
    ],
)
def test_linux_launch_failure_does_not_log_the_link(
    monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    logs = _record(monkeypatch, platform_linux)
    monkeypatch.setattr(platform_linux, 'get_selected_linux_client_installation', lambda: None)
    monkeypatch.setattr(platform_linux.shutil, 'which', _ignore)

    assert not platform_linux.launch_as_standard_user(link)

    assert logs
    assert SECRET not in '\n'.join(logs)


#
# Output of a managed Rosemary
#


@pytest.mark.parametrize(
    'link',
    [
        *PRIVATE_LINKS,
        f'roblox:placeId=1234&linkCode={SECRET}',
        f'roblox-player:launchmode:play+gameinfo:{SECRET}',
    ],
)
def test_rosemary_output_redacts_every_kind_of_launch_link(link: str) -> None:
    lines = diagnostics.sanitize_output(f'dyld: failed to open {link} (code 1)'.encode())

    assert lines == ['dyld: failed to open <Roblox launch URI redacted> (code 1)']


def test_rosemary_output_keeps_ordinary_text_about_roblox() -> None:
    line = 'roblox: Library not loaded by com.roblox.RobloxPlayer: missing.dylib'

    assert diagnostics.sanitize_output(line.encode()) == [line]
