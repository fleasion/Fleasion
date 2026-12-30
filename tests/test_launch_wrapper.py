"""Fleasion's launch wrapper sends Roblox through the proxy only while Fleasion runs."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux launchers only')

from PySide6.QtCore import QProcess

from fleasion.app import launch_wrappers
from fleasion.app.launch_wrappers import LaunchWrapperUpdates
from fleasion.config.settings import Settings
from fleasion.gui.settings_tab import SettingsTab
from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.linux.clients import launch_wrapper
from fleasion.utils.linux.clients.launch_wrapper import ProxyFile

if TYPE_CHECKING:
    from collections.abc import Iterator

# pyright: reportPrivateUsage=false

QUADRA, NUTMEG = LinuxClientKey.QUADRA, LinuxClientKey.NUTMEG
STUD, CORDIAL = LinuxClientKey.STUD, LinuxClientKey.CORDIAL
APP_ID = 'org.quadrahq.Quadra'
PROXY = 'http://127.0.0.1:58443'
LINES = f'https_proxy={PROXY}\nno_proxy=localhost'
SHOW = [sys.executable, '-c', 'import os; print(os.environ.get("ROSEMARY_ENVIRON", ""), end="")']


def _entry(key: LinuxClientKey = QUADRA) -> str:
    return launch_wrapper._with_entry(key, '')


def _guest_variables(wrapper: str, **environment: str) -> str:
    """Start a program as Quadra would, and return the variables meant for Roblox."""
    environment = {'PATH': os.environ['PATH'], **environment}
    environment.setdefault('XDG_RUNTIME_DIR', os.environ['XDG_RUNTIME_DIR'])
    process = subprocess.run(
        [*shlex.split(wrapper), *SHOW], env=environment, capture_output=True, text=True, check=True
    )
    assert process.stderr == ''
    return process.stdout


@pytest.fixture
def proxy_file() -> Iterator[ProxyFile]:
    proxy_file = ProxyFile()
    yield proxy_file
    proxy_file.withdraw()


#
# Starting Roblox
#


def test_roblox_uses_the_proxy_only_while_it_is_published(proxy_file: ProxyFile) -> None:
    assert _guest_variables(_entry(), ROSEMARY_ENVIRON='LANG') == 'LANG'

    proxy_file.publish(QUADRA, APP_ID, PROXY, LINES)
    assert _guest_variables(_entry(), ROSEMARY_ENVIRON='LANG') == f'LANG\n{LINES}'
    assert _guest_variables(_entry()).strip() == LINES
    assert _guest_variables(_entry(NUTMEG)) == ''

    proxy_file.withdraw()
    assert _guest_variables(_entry(), ROSEMARY_ENVIRON='LANG') == 'LANG'


def test_a_flatpak_reads_the_file_in_its_own_folder(proxy_file: ProxyFile) -> None:
    proxy_file.publish(QUADRA, APP_ID, PROXY, LINES)
    Path(os.environ['XDG_RUNTIME_DIR'], 'fleasion-quadra').unlink()
    assert _guest_variables(_entry()) == ''
    assert _guest_variables(_entry(), FLATPAK_ID=APP_ID).strip() == LINES


def test_variables_that_are_there_already_are_not_repeated(proxy_file: ProxyFile) -> None:
    proxy_file.publish(QUADRA, APP_ID, PROXY, LINES)
    assert _guest_variables(_entry(), ROSEMARY_ENVIRON=LINES) == LINES


def test_a_crashed_fleasion_leaves_nothing_that_matters() -> None:
    code = (
        'import sys, time; from fleasion.utils.linux.clients.launch_wrapper import proxy_file; '
        'proxy_file.publish("quadra", *sys.argv[1:]); print("ready", flush=True); time.sleep(60)'
    )
    with subprocess.Popen(
        [sys.executable, '-c', code, APP_ID, PROXY, LINES], stdout=subprocess.PIPE
    ) as fleasion:
        assert fleasion.stdout is not None
        assert fleasion.stdout.readline() == b'ready\n'
        assert _guest_variables(_entry()).strip() == LINES
        fleasion.send_signal(signal.SIGKILL)

    file = Path(os.environ['XDG_RUNTIME_DIR'], 'fleasion-quadra')
    assert file.exists()
    assert _guest_variables(_entry()) == ''
    file.unlink()


def test_the_old_process_keeps_the_file_of_a_restarted_fleasion(proxy_file: ProxyFile) -> None:
    old = ProxyFile()
    old.publish(QUADRA, APP_ID, 'http://127.0.0.1:1', 'https_proxy=http://127.0.0.1:1')
    proxy_file.publish(QUADRA, APP_ID, PROXY, LINES)
    old.withdraw()
    assert _guest_variables(_entry()).strip() == LINES


def test_the_users_own_wrapper_still_runs() -> None:
    wrapper = launch_wrapper._with_entry(QUADRA, 'env ROSEMARY_ENVIRON="a b"')
    assert _guest_variables(wrapper) == 'a b'


def _show(words: list[str], tmp_path: Path, *program: str) -> str:
    """Run a program behind the wrapper, and return its two proxy variables."""
    script = tmp_path / program[0]
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('#!/bin/sh\nprintf "%s|%s|%s" "$https_proxy" "$ROSEMARY_ENVIRON" "$*"\n')
    script.chmod(0o700)
    environment = {name: os.environ[name] for name in ('PATH', 'XDG_RUNTIME_DIR')}
    process = subprocess.run(
        [*words, str(script), *program[1:]],
        env=environment, capture_output=True, text=True, check=True,
    )
    assert process.stderr == ''
    return process.stdout


def test_stud_splits_its_wrapper_like_qt(proxy_file: ProxyFile, tmp_path: Path) -> None:
    words = QProcess.splitCommand(_entry(STUD))
    assert words == shlex.split(_entry(QUADRA).replace('quadra', 'stud'))
    assert _show(words, tmp_path, 'rosemary', 'run', 'a  b') == '||run a  b'

    proxy_file.publish(STUD, APP_ID, PROXY, LINES)
    player = '/stud/client/version-1/RobloxPlayer.app/Contents/MacOS/RobloxPlayer'
    assert _show(words, tmp_path, 'rosemary', 'run', player) == f'|\n{LINES}|run {player}'


def test_studio_never_goes_through_the_proxy(proxy_file: ProxyFile, tmp_path: Path) -> None:
    proxy_file.publish(STUD, APP_ID, PROXY, LINES)
    words = QProcess.splitCommand(_entry(STUD))
    studio = '/stud/client/version-1/RobloxStudio.app/Contents/MacOS/RobloxStudio'
    assert _show(words, tmp_path, 'rosemary', 'run', studio) == f'||run {studio}'


def test_cordial_sends_either_roblox_through_the_proxy(
    proxy_file: ProxyFile, tmp_path: Path
) -> None:
    proxy_file.publish(CORDIAL, APP_ID, PROXY, LINES)
    words = shlex.split(_entry(CORDIAL))
    android = _show(words, tmp_path, 'bin/cordial-run', '--lib-dir', '/builds/1')
    assert android == f'{PROXY}||--lib-dir /builds/1'
    macos = _show(words, tmp_path, 'bin/cordial-rosemary', '--app', '/RobloxPlayer.app')
    assert macos == f'|\n{LINES}|--app /RobloxPlayer.app'


#
# The launchers' settings
#


@pytest.mark.parametrize(
    'own', ['', 'gamemoderun', 'gamescope -f -W 1920 --', "sh -c 'exec \"$@\"' mine"]
)
@pytest.mark.parametrize('key', [QUADRA, NUTMEG, STUD, CORDIAL])
def test_adding_twice_and_removing_keeps_the_users_wrapper(key: LinuxClientKey, own: str) -> None:
    once = launch_wrapper._with_entry(key, own)
    assert launch_wrapper._with_entry(key, once) == once
    assert once.endswith(own)
    assert launch_wrapper._without_entry(once) == own


def test_nutmegs_leading_variables_stay_in_front() -> None:
    wrapper = launch_wrapper._with_entry(NUTMEG, 'A=1 B="x y" gamescope -- %command% --z')
    assert shlex.split(wrapper)[:3] == ['A=1', 'B=x y', 'sh']
    assert wrapper.endswith(' gamescope -- %command% --z')


def test_quadras_other_settings_stay_as_they_are(tmp_path: Path) -> None:
    settings = tmp_path / 'config.toml'
    original = '# Mine\nrunner = "Quadra"\nlaunch_wrapper = "gamemoderun"\n'
    settings.write_text(original)
    settings.chmod(0o640)
    assert not launch_wrapper.is_installed(QUADRA, settings)

    assert launch_wrapper.install(QUADRA, settings)
    assert launch_wrapper.is_installed(QUADRA, settings)
    assert settings.read_text().startswith('# Mine\n')
    assert settings.stat().st_mode & 0o777 == 0o640

    # Quadra would copy the Player's wrapper to Studio otherwise
    assert tomllib.loads(settings.read_text())['studio_launch_wrapper'] == 'gamemoderun'

    assert launch_wrapper.uninstall(QUADRA, settings)
    assert settings.read_text().startswith(original)


def test_nutmegs_settings_are_made_when_there_are_none(tmp_path: Path) -> None:
    settings = tmp_path / 'nutmeg/config.json'
    assert launch_wrapper.uninstall(NUTMEG, settings)
    assert not settings.exists()
    assert launch_wrapper.install(NUTMEG, settings)
    assert launch_wrapper.is_installed(NUTMEG, settings)

    settings.write_text(json.dumps({'gamemode': True, **json.loads(settings.read_text())}))
    assert launch_wrapper.uninstall(NUTMEG, settings)
    assert json.loads(settings.read_text()) == {'gamemode': True, 'wrapper_command': ''}


@pytest.mark.parametrize(('key', 'name'), [(STUD, 'launchWrapper'), (CORDIAL, 'launch_wrapper')])
def test_stud_and_cordial_keep_their_other_settings(
    key: LinuxClientKey, name: str, tmp_path: Path
) -> None:
    settings = tmp_path / 'settings.json'
    original = {name: 'gamemoderun', 'fps': 144, 'title': 'é'}
    settings.write_text(json.dumps(original))
    assert launch_wrapper.install(key, settings)
    assert launch_wrapper.is_installed(key, settings)
    changed = json.loads(settings.read_text())
    assert changed.pop(name).endswith(' fleasion gamemoderun')
    assert changed == {'fps': 144, 'title': 'é'}
    assert launch_wrapper.uninstall(key, settings)
    assert json.loads(settings.read_text()) == original


@pytest.mark.parametrize(
    ('key', 'damaged'), [(QUADRA, 'runner = '), (NUTMEG, '{"a":'), (NUTMEG, '[]')]
)
def test_damaged_and_linked_settings_are_left_alone(
    key: LinuxClientKey, damaged: str, tmp_path: Path
) -> None:
    settings = tmp_path / 'settings'
    settings.write_text(damaged)
    link = tmp_path / 'link'
    link.symlink_to(settings)
    for path in (settings, link):
        assert not launch_wrapper.install(key, path)
        assert not launch_wrapper.uninstall(key, path)
    assert settings.read_text() == damaged


@pytest.mark.parametrize(
    ('key', 'name', 'words', 'expected'),
    [
        (QUADRA, 'quadra', ['/tmp/.mount_x/usr/bin/quadra'], True),
        (QUADRA, 'python3', ['python3', 'quadra'], False),
        (STUD, 'stud', ['/usr/bin/stud', '--roblox'], True),
        (CORDIAL, 'cordial-shell', ['cordial-shell'], True),
        (CORDIAL, 'cordial-run', ['cordial-run'], False),
        (NUTMEG, 'python3', ['python3', '-m', 'nutmeg'], True),
        (NUTMEG, 'python3', ['python3', '/usr/bin/nutmeg', 'settings'], True),
        (NUTMEG, 'python3', ['python3', '-m', 'nutmeg', 'launch', 'roblox:1'], False),
        (NUTMEG, 'python3', ['python3', '-m', 'nutmeg', 'watch'], False),
    ],
)
def test_only_a_launcher_that_would_save_counts_as_open(
    key: LinuxClientKey, name: str, words: list[str], expected: bool, tmp_path: Path
) -> None:
    process = tmp_path / '42'
    process.mkdir()
    (process / 'comm').write_text(f'{name}\n')
    (process / 'cmdline').write_text('\0'.join(words) + '\0')
    assert launch_wrapper.is_launcher_open(key, tmp_path) is expected


#
# Following the setting
#


class _Launcher:
    """A Quadra that is or isn't open."""

    def __init__(self, settings: Path) -> None:
        self.settings = settings
        self.open = False
        self.notices: list[str] = []

    @property
    def has_wrapper(self) -> bool:
        return launch_wrapper.is_installed(QUADRA, self.settings)

    def updates(self, *, enabled: bool = True) -> LaunchWrapperUpdates:
        return LaunchWrapperUpdates(Settings(launch_wrapper=enabled), self.notices.append)


@pytest.fixture
def launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Launcher:
    settings = tmp_path / 'config.toml'
    settings.write_text('runner = "Quadra"\n')
    launcher = _Launcher(settings)
    installation = SimpleNamespace(key=QUADRA, display_name='Quadra')
    platform = SimpleNamespace(
        wrapped_launcher_installations=lambda: (installation,),
        launcher_settings_path=lambda _installation: settings,
    )
    monkeypatch.setattr(launch_wrappers, 'platform_linux', platform)
    monkeypatch.setattr(launch_wrapper, 'is_launcher_open', lambda _key: launcher.open)
    return launcher


def test_the_wrapper_is_added_by_default_without_a_notice(launcher: _Launcher) -> None:
    assert Settings().launch_wrapper
    updates = launcher.updates()
    updates.apply()
    assert not launcher.has_wrapper

    launch_wrapper.pending.add(QUADRA)
    updates.apply()
    assert launcher.has_wrapper
    assert not launch_wrapper.pending
    assert launcher.notices == []


def test_an_open_launcher_is_changed_once_it_closes(launcher: _Launcher) -> None:
    updates = launcher.updates()
    launcher.open = True
    launch_wrapper.pending.add(QUADRA)
    for _ in range(3):
        updates.apply()
    assert launcher.notices == ['Quadra']
    assert not launcher.has_wrapper

    launcher.open = False
    updates.apply()
    assert launcher.has_wrapper


def test_turned_off_it_is_removed_once_the_launcher_closes(launcher: _Launcher) -> None:
    assert launch_wrapper.install(QUADRA, launcher.settings)
    launcher.open = True
    updates = launcher.updates(enabled=False)
    updates.apply()
    assert launcher.has_wrapper

    launcher.open = False
    updates.apply()
    assert not launcher.has_wrapper
    assert launcher.notices == []


def test_turned_off_it_is_never_added(launcher: _Launcher) -> None:
    launch_wrapper.pending.add(QUADRA)
    launcher.updates(enabled=False).apply()
    assert not launcher.has_wrapper


@pytest.mark.usefixtures('qapp')
def test_the_checkbox_changes_the_launchers(launcher: _Launcher) -> None:
    updates = launcher.updates()
    settings = updates._settings
    checkbox_owner = SimpleNamespace(_settings=settings)
    for checked in (True, False, True):
        SettingsTab._on_launch_wrapper_toggled(checkbox_owner, checked)  # pyright: ignore[reportArgumentType]
        updates.apply()
        assert launcher.has_wrapper is checked
