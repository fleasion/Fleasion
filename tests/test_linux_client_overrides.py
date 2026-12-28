"""Arming, clearing and recovering the proxy settings of Linux Roblox clients."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.runtime.linux_client import LinuxClientSession
from fleasion.utils.linux import client_registry, desktop as platform_linux
from fleasion.utils.linux.client_keys import LinuxClientKey, LinuxClientRuntime
from fleasion.utils.linux.client_registry import LinuxClientInstallation, detect_installed_clients
from fleasion.utils.linux.clients import quadra_proxy_override, sober_bootstrap_keys
from fleasion.utils.linux.clients.nutmeg import NUTMEG_APP_ID, NUTMEG_DESKTOP_ID

if TYPE_CHECKING:
    from collections.abc import Sequence

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux clients only')

PROXY = 'http://127.0.0.1:58443'
NEXT_PROXY = 'http://127.0.0.1:58444'


class _Machine:
    """A Linux desktop in a temporary folder, whose programs only record their calls."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.programs: dict[str, str] = {}
        self.flatpaks: set[str] = set()
        self.ran: list[list[str]] = []
        self.launched: list[tuple[list[str], dict[str, str]]] = []

    def install(self, name: str) -> Path:
        program = self.home / 'bin' / name
        program.parent.mkdir(exist_ok=True)
        program.write_bytes(b'program')
        program.chmod(0o755)
        self.programs[name] = str(program)
        return program

    def which(self, name: str) -> str | None:
        return self.programs.get(name)

    def installations(self) -> tuple[LinuxClientInstallation, ...]:
        proc = self.home / 'proc'
        proc.mkdir(exist_ok=True)
        return detect_installed_clients(
            home=self.home, environ={}, which=self.which, run=self._flatpak_info, proc_root=proc
        )

    def select(self, key: LinuxClientKey) -> LinuxClientInstallation:
        return next(item for item in self.installations() if item.key is key)

    def _flatpak_info(
        self, args: Sequence[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 0 if args[-1] in self.flatpaks else 1, '', '')

    def run(self, args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.ran.append(args)
        return subprocess.CompletedProcess(args, 0, '', '')

    def popen(
        self, args: list[str], *, extra_env: dict[str, str] | None = None, cwd: Path | None = None
    ) -> None:
        del cwd
        self.launched.append((args, extra_env or {}))


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Machine:
    found = _Machine(tmp_path)
    state = tmp_path / 'fleasion'
    monkeypatch.setattr(platform_linux, 'USER_HOME', tmp_path)
    monkeypatch.setattr(platform_linux, 'LINUX_PROXY_OVERRIDE_STATE', state / 'override.json')
    monkeypatch.setattr(platform_linux, 'NUTMEG_PROXY_OVERRIDE_STATE', state / 'nutmeg.json')
    monkeypatch.setattr(platform_linux, 'QUADRA_PROXY_OVERRIDE_STATE', state / 'quadra.json')
    monkeypatch.setattr(platform_linux, 'SOBER_NATIVE_KEYLOG_OVERRIDE_STATE', state / 'keys.json')
    monkeypatch.setattr(
        platform_linux, 'NUTMEG_CONFIG_PATH', tmp_path / '.config/nutmeg/config.json'
    )
    monkeypatch.setattr(
        platform_linux, 'QUADRA_CONFIG_PATH', tmp_path / '.config/quadra/config.toml'
    )
    for name in (
        '_active_linux_proxy_client_key',
        '_active_native_proxy_url',
        '_active_rosemary_proxy_url',
    ):
        monkeypatch.setattr(platform_linux, name, None)
    monkeypatch.setattr(platform_linux, 'linux_client_installations', found.installations)
    monkeypatch.setattr(platform_linux.shutil, 'which', found.which)
    monkeypatch.setattr(client_registry.shutil, 'which', found.which)
    monkeypatch.setattr(platform_linux, '_standard_user_run', found.run)
    monkeypatch.setattr(platform_linux, '_standard_user_popen', found.popen)
    for name in ('ROSEMARY_PREFIX', 'ROSEMARY_PREFIX_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME'):
        monkeypatch.delenv(name, raising=False)
    return found


#
# Native copies of Nightcap and Cordial
#


def _install_native(machine: _Machine, key: LinuxClientKey) -> LinuxClientInstallation:
    if key is LinuxClientKey.CORDIAL:
        machine.install('cordial-shell')
    else:
        machine.install('mocktail')
    if key is LinuxClientKey.NIGHTCAP:
        desktop = (
            machine.home
            / '.local/share/applications'
            / client_registry.NIGHTCAP_CLIENT.desktop_id
        )
        desktop.parent.mkdir(parents=True)
        desktop.write_text('[Desktop Entry]\nName=Nightcap\nExec=mocktail %u\n')
    installation = machine.select(key)
    assert installation.client.runtime is LinuxClientRuntime.NATIVE
    return installation


@pytest.mark.parametrize(
    'key', [LinuxClientKey.NIGHTCAP, LinuxClientKey.CORDIAL, LinuxClientKey.MOCKTAIL]
)
@pytest.mark.parametrize('has_flatpak', [False, True])
def test_native_client_starts_with_the_proxy(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, key: LinuxClientKey, has_flatpak: bool
) -> None:
    if has_flatpak:
        machine.install('flatpak')
    installation = _install_native(machine, key)
    monkeypatch.setattr(
        platform_linux, 'get_selected_linux_client_installation', lambda: installation
    )
    session = LinuxClientSession(installation)

    assert session.arm_env_proxy_override(PROXY, splice=True)
    assert platform_linux.native_proxy_environment()['HTTPS_PROXY'] == PROXY
    assert platform_linux.launch_as_standard_user('roblox-player:synthetic')
    assert machine.launched[-1][1]['HTTPS_PROXY'] == PROXY

    assert session.clear_env_proxy_override()
    assert platform_linux.native_proxy_environment() == {}
    # Nothing about a native client belongs in Flatpak's own settings
    assert machine.ran == []


def test_switching_a_client_from_flatpak_to_native_clears_both(machine: _Machine) -> None:
    machine.install('flatpak')
    app_id = client_registry.CORDIAL_CLIENT.app_id
    machine.flatpaks.add(app_id)
    key = LinuxClientKey.CORDIAL
    assert platform_linux.set_linux_client_env_proxy_override(PROXY, client_key=key)
    assert machine.ran[-1][-1] == app_id

    machine.flatpaks.clear()
    _install_native(machine, key)
    assert platform_linux.set_linux_client_env_proxy_override(NEXT_PROXY, client_key=key)
    assert platform_linux.clear_linux_client_env_proxy_override(client_key=key)
    assert '--unset-env=HTTPS_PROXY' in machine.ran[-1]
    assert platform_linux.native_proxy_environment(machine.select(key)) == {}
    assert not platform_linux.LINUX_PROXY_OVERRIDE_STATE.exists()


@pytest.mark.parametrize('key', [LinuxClientKey.MOCKTAIL, LinuxClientKey.CORDIAL])
def test_uninstalled_native_client_does_not_block_the_next_one(
    machine: _Machine, key: LinuxClientKey
) -> None:
    machine.install('flatpak')
    machine.flatpaks.add(client_registry.SOBER_CLIENT.app_id)
    session = LinuxClientSession(_install_native(machine, key))
    assert session.arm_env_proxy_override(PROXY, splice=False)

    machine.programs = {'flatpak': machine.programs['flatpak']}
    assert not any(item.key is key for item in machine.installations())
    assert platform_linux.set_linux_client_env_proxy_override(
        NEXT_PROXY, client_key=LinuxClientKey.SOBER
    )
    assert session.clear_env_proxy_override()


#
# Quadra's settings file
#


def _quadra_entry(name: str, value: str) -> str:
    return f'\n[[environment_variables]]\nname = "{name}"\nvalue = "{value}"\nenabled = true\n'


def _quadra_values(config: Path) -> list[tuple[str, str]]:
    settings = tomllib.loads(config.read_text(encoding='utf-8'))
    entries = cast('list[dict[str, str]]', settings.get('environment_variables', []))
    return [(entry['name'], entry['value']) for entry in entries]


def test_deleted_quadra_settings_do_not_block_other_clients(machine: _Machine) -> None:
    config = platform_linux.QUADRA_CONFIG_PATH
    config.parent.mkdir(parents=True)
    config.write_text('runner = "Quadra"\n')
    assert quadra_proxy_override.arm(PROXY, config, platform_linux.QUADRA_PROXY_OVERRIDE_STATE)

    config.unlink()
    assert platform_linux.recover_stale_linux_client_env_proxy_override()
    assert not platform_linux.QUADRA_PROXY_OVERRIDE_STATE.exists()
    assert not config.exists()


def test_quadra_cleanup_follows_entries_that_moved(tmp_path: Path) -> None:
    config, state = tmp_path / 'config.toml', tmp_path / 'state.json'
    first, second = _quadra_entry('FIRST', '1'), _quadra_entry('SECOND', '2')
    config.write_text(first + second)
    assert quadra_proxy_override.arm(PROXY, config, state)

    # The user deletes a variable of their own in Quadra meanwhile
    config.write_text(config.read_text().replace(first.strip(), '', 1))
    assert ('FIRST', '1') not in _quadra_values(config)
    assert quadra_proxy_override.clear(config, state)
    assert _quadra_values(config) == [('SECOND', '2')]


def test_quadra_cleanup_keeps_the_users_identical_entries(tmp_path: Path) -> None:
    config, state = tmp_path / 'config.toml', tmp_path / 'state.json'
    extra = _quadra_entry('EXTRA', '1')
    own = _quadra_entry('NO_PROXY', 'localhost,127.0.0.1,::1')
    config.write_text(extra + own)
    assert quadra_proxy_override.arm(PROXY, config, state)
    config.write_text(config.read_text().replace(extra.strip(), '', 1))
    assert quadra_proxy_override.clear(config, state)
    assert _quadra_values(config) == [('NO_PROXY', 'localhost,127.0.0.1,::1')]


def test_quadra_cleanup_accepts_a_record_without_counts(tmp_path: Path) -> None:
    config, state = tmp_path / 'config.toml', tmp_path / 'state.json'
    config.write_text(_quadra_entry('NO_PROXY', 'localhost,127.0.0.1,::1'))
    assert quadra_proxy_override.arm(PROXY, config, state)
    record = json.loads(state.read_text())
    del record['prior_matches']
    state.write_text(json.dumps(record))
    assert quadra_proxy_override.clear(config, state)
    assert _quadra_values(config) == [('NO_PROXY', 'localhost,127.0.0.1,::1')]


#
# Nutmeg
#


@pytest.mark.parametrize('downloaded', [True, False])
def test_nutmeg_without_a_host_rosemary_joins_through_its_launcher(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, downloaded: bool
) -> None:
    machine.install('gtk-launch')
    sandbox = machine.home / '.var/app' / NUTMEG_APP_ID
    if downloaded:
        contents = sandbox / 'data/nutmeg/versions/guid-arm64/RobloxPlayer.app/Contents'
        for name in ('MacOS/RobloxPlayer', 'Resources/ssl/cacert.pem'):
            (contents / name).parent.mkdir(parents=True)
            (contents / name).write_bytes(b'content')
    config = sandbox / 'config/nutmeg/config.json'
    config.parent.mkdir(parents=True)
    config.write_text('{}')
    desktop = machine.home / '.local/share/applications' / NUTMEG_DESKTOP_ID
    desktop.parent.mkdir(parents=True)
    desktop.write_text(f'[Desktop Entry]\nExec=flatpak run {NUTMEG_APP_ID} %u\n')

    installation = machine.select(LinuxClientKey.NUTMEG)
    assert installation.executable is None
    monkeypatch.setattr(
        platform_linux, 'get_selected_linux_client_installation', lambda: installation
    )
    assert LinuxClientSession(installation).arm_env_proxy_override(PROXY, splice=True)
    assert json.loads(config.read_text())['extra_env']['HTTPS_PROXY'] == PROXY

    assert platform_linux.launch_as_standard_user('roblox-player:synthetic')
    assert machine.launched[-1][0] == [
        machine.programs['gtk-launch'],
        NUTMEG_APP_ID,
        'roblox-player:synthetic',
    ]


#
# Sober's key log
#


@pytest.fixture
def keylog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, machine: _Machine) -> Path:
    machine.install('flatpak')
    runtime = tmp_path / 'runtime'
    runtime.mkdir(mode=0o700)
    path = runtime / '.fleasion-native-tls.keys'
    monkeypatch.setattr(sober_bootstrap_keys, 'native_keylog_path', lambda: path)
    return path


def test_keylog_an_open_sober_wrote_again_is_taken_over(keylog: Path) -> None:
    assert platform_linux.arm_sober_native_keylog_override()
    assert platform_linux.clear_sober_native_keylog_override()

    # Sober outlived Fleasion, and still has the path in its environment
    keylog.write_text('# a later connection\n')
    keylog.chmod(0o644)
    assert platform_linux.arm_sober_native_keylog_override()
    assert keylog.stat().st_mode & 0o777 == 0o600
    assert keylog.read_text() == '# a later connection\n'
    assert platform_linux.clear_sober_native_keylog_override()
    assert not keylog.exists()


def test_leftover_keylog_with_a_second_link_is_refused(keylog: Path, tmp_path: Path) -> None:
    other = tmp_path / 'other'
    other.write_text('keep')
    other.chmod(0o644)
    keylog.hardlink_to(other)
    assert not platform_linux.arm_sober_native_keylog_override()
    assert other.read_text() == 'keep'
    assert other.stat().st_mode & 0o777 == 0o644
    assert not platform_linux.SOBER_NATIVE_KEYLOG_OVERRIDE_STATE.exists()


def test_a_users_own_large_keylog_is_reused(keylog: Path, tmp_path: Path) -> None:
    with keylog.open('wb') as stream:
        stream.truncate(9 * 1024 * 1024)
    assert sober_bootstrap_keys.reusable_preconfigured_keylog(keylog, tmp_path / 'state.json')
