"""Nightcap Mac, which runs macOS Roblox in its own process without Rosemary."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from libfleasion.keyscan import Secrets, StopToken

from fleasion.modifications import fflag_static, platform_targets
from fleasion.proxy.transport import splice_keys
from fleasion.utils.linux import client_registry, desktop as platform_linux
from fleasion.utils.linux.client_keys import (
    ROSEMARY_CLIENT_KEYS,
    LinuxClientKey,
    LinuxClientRuntime,
)
from fleasion.utils.linux.client_registry import (
    NIGHTCAP_CLIENT,
    NIGHTCAP_MAC_APPIMAGE_DESKTOP_ID,
    NIGHTCAP_MAC_CLIENT,
    CommandRunner,
    LinuxClientInstallation,
    detect_installed_clients,
    find_running_client_starts,
    running_mocktail_players,
    running_nightcap_mac_players,
)
from fleasion.utils.roblox import auth as roblox_auth

if TYPE_CHECKING:
    from collections.abc import Sequence

_PLAYER = '/data/nightcap/payloads/v1/RobloxPlayer.app/Contents/MacOS/RobloxPlayer'
_FLATPAK_SCOPE = '0::/user.slice/app-flatpak-io.github.CoderDayton.nightcap-mac-12.scope'
_STUDIO = '/data/nightcap/studio/v1/RobloxStudio.app/Contents/MacOS/RobloxStudio'


def _installed(
    home: Path, runtime: LinuxClientRuntime = LinuxClientRuntime.NATIVE
) -> LinuxClientInstallation:
    client = replace(NIGHTCAP_MAC_CLIENT, runtime=runtime)
    program = 'flatpak' if runtime is LinuxClientRuntime.FLATPAK else 'nightcap'
    return LinuxClientInstallation(
        client, client.paths(home=home, environ={}), Path('/usr/bin') / program
    )


def _process(
    proc_root: Path, pid: int, *argv: str, mapped: str, cgroup: str = '', ticks: int = 500
) -> None:
    process = proc_root / str(pid)
    process.mkdir(parents=True)
    (process / 'comm').write_text('Main\n')
    (process / 'exe').symlink_to(argv[0])
    (process / 'cmdline').write_bytes(b'\0'.join(arg.encode() for arg in argv) + b'\0')
    (process / 'cgroup').write_text(cgroup)
    (process / 'maps').write_text(f'1000-2000 r-xp 00000000 00:01 7 {mapped}\n')
    (process / 'stat').write_text(
        f'{pid} (Main) S ' + ' '.join(['0'] * 18 + [str(ticks)] + ['0'] * 2)
    )


def _add_build(data_root: Path, name: str) -> Path:
    contents = data_root / 'payloads' / name / 'RobloxPlayer.app/Contents'
    for file in ('MacOS/RobloxPlayer', 'Resources/ssl/cacert.pem', 'Resources/content/a.png'):
        (contents / file).parent.mkdir(parents=True, exist_ok=True)
        (contents / file).write_bytes(name.encode())
    return contents


def _program(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'program')
    path.chmod(0o755)
    return path


def _nothing_in_flatpak(
    command: Sequence[str], **_kwargs: object
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(command), 1, '', '')


@pytest.mark.parametrize('runtime', [LinuxClientRuntime.NATIVE, LinuxClientRuntime.FLATPAK])
def test_folders_and_launch_command(tmp_path: Path, runtime: LinuxClientRuntime) -> None:
    installation = _installed(tmp_path, runtime)
    link = 'roblox-player:synthetic'
    if runtime is LinuxClientRuntime.FLATPAK:
        data = tmp_path / '.var/app/io.github.CoderDayton.nightcap-mac/data/nightcap'
        start = ['/usr/bin/flatpak', 'run', 'io.github.CoderDayton.nightcap-mac']
        join = [*start, link]
    else:
        data = tmp_path / '.local/share/nightcap'
        start = ['/usr/bin/nightcap']
        join = [*start, '--launch-uri', link]
    assert installation.paths.data_root == data
    assert installation.paths.resource_roots == (data / 'mods/files',)
    assert installation.launch_command() == [*start, '--play']
    assert installation.launch_command(link) == join


@pytest.mark.parametrize('appimage', [False, True])
def test_native_copy_is_found(tmp_path: Path, appimage: bool) -> None:
    program = _program(tmp_path / 'apps/nightcap')
    if appimage:
        entry = tmp_path / '.local/share/applications' / NIGHTCAP_MAC_APPIMAGE_DESKTOP_ID
        entry.parent.mkdir(parents=True)
        entry.write_text(f'[Desktop Entry]\nExec="{program}" %u\n')

    def which(name: str) -> str | None:
        return str(program) if name == 'nightcap' and not appimage else None

    installed = detect_installed_clients(
        home=tmp_path, environ={}, which=which, run=cast('CommandRunner', _nothing_in_flatpak)
    )
    assert [(item.key, item.executable) for item in installed] == [
        (LinuxClientKey.NIGHTCAP_MAC, program)
    ]
    assert installed[0].client.runtime is LinuxClientRuntime.NATIVE


def test_sign_in_is_left_alone(tmp_path: Path) -> None:
    assert client_registry.linux_client_cookie_store(_installed(tmp_path)) is None
    assert LinuxClientKey.NIGHTCAP_MAC not in roblox_auth.LINUX_LOCAL_AUTH_PROVIDERS_BY_KEY
    assert LinuxClientKey.NIGHTCAP_MAC not in ROSEMARY_CLIENT_KEYS


def test_only_the_player_counts_as_running(tmp_path: Path) -> None:
    proc = tmp_path / 'proc'
    _process(proc, 101, '/usr/bin/nightcap', '--play', mapped=_PLAYER)
    _process(
        proc,
        102,
        '/app/bin/nightcap',
        mapped=f'{_PLAYER} (deleted)',
        cgroup=_FLATPAK_SCOPE,
        ticks=900,
    )
    _process(proc, 103, '/usr/bin/nightcap', '--studio', mapped=_STUDIO)
    _process(proc, 104, '/usr/bin/nightcap', '--studio-mcp', mapped='/usr/lib/libc.so.6')
    _process(proc, 105, '/usr/bin/other', _PLAYER, mapped=_PLAYER)

    assert [session.pid for session in running_nightcap_mac_players(proc_root=proc)] == [101, 102]


@pytest.mark.parametrize(
    ('runtime', 'pid', 'ticks'),
    [(LinuxClientRuntime.NATIVE, 101, 500), (LinuxClientRuntime.FLATPAK, 102, 900)],
)
def test_two_installed_copies_are_told_apart(
    tmp_path: Path, runtime: LinuxClientRuntime, pid: int, ticks: int
) -> None:
    proc = tmp_path / 'proc'
    _process(proc, 101, '/usr/bin/nightcap', mapped=_PLAYER)
    _process(proc, 102, '/app/bin/nightcap', mapped=_PLAYER, cgroup=_FLATPAK_SCOPE, ticks=900)

    installation = _installed(tmp_path, runtime)
    players = running_nightcap_mac_players(installation, proc_root=proc)
    assert [session.pid for session in players] == [pid]
    assert find_running_client_starts([installation], proc_root=proc) == {'nightcap-mac': ticks}


def test_proxy_is_given_in_its_own_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = {
        'NIGHTCAP_HTTP_PROXY_SCHEME': 'http',
        'NIGHTCAP_HTTP_PROXY_HOST': '127.0.0.1',
        'NIGHTCAP_HTTP_PROXY_PORT': '58443',
        'NIGHTCAP_USE_SYSTEM_PROXY': '0',
    }
    monkeypatch.setattr(platform_linux, '_active_native_proxy_url', 'http://127.0.0.1:58443')
    assert platform_linux.native_proxy_environment(_installed(tmp_path)) == expected
    monkeypatch.setattr(platform_linux, '_active_native_proxy_url', None)
    assert platform_linux.native_proxy_environment(_installed(tmp_path)) == {}


def test_flatpak_override_is_added_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _installed(tmp_path, LinuxClientRuntime.FLATPAK)
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, '', '')

    def find(_key: str) -> LinuxClientInstallation:
        return installation

    def flatpak(_name: str) -> str:
        return '/usr/bin/flatpak'

    monkeypatch.setattr(platform_linux, 'LINUX_PROXY_OVERRIDE_STATE', tmp_path / 'state.json')
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(platform_linux, '_active_native_proxy_url', None)
    monkeypatch.setattr(platform_linux, '_installation_for_client_key', find)
    monkeypatch.setattr(platform_linux, '_standard_user_run', run)
    monkeypatch.setattr(platform_linux.shutil, 'which', flatpak)

    key = LinuxClientKey.NIGHTCAP_MAC
    assert platform_linux.set_linux_client_env_proxy_override(
        'http://127.0.0.1:58443', client_key=key
    )
    assert platform_linux.clear_linux_client_env_proxy_override(client_key=key)

    added, removed = commands
    assert '--env=NIGHTCAP_HTTP_PROXY_PORT=58443' in added
    assert added[-1] == removed[-1] == installation.app_id
    names = {word.split('=')[1] for word in added if word.startswith('--env=')}
    assert names == {word.split('=')[1] for word in removed if word.startswith('--unset-env=')}


def test_android_nightcap_does_not_match(tmp_path: Path) -> None:
    """The Android app ID is the start of this one, so only the program tells them apart."""
    proc = tmp_path / 'proc'
    _process(proc, 101, '/app/bin/nightcap', mapped=_PLAYER, cgroup=_FLATPAK_SCOPE)
    _process(proc, 102, '/usr/bin/mocktail', mapped='/game/libroblox.so')

    assert [session.pid for session in running_nightcap_mac_players(proc_root=proc)] == [101]
    assert running_mocktail_players(proc_root=proc, flatpak_id=NIGHTCAP_CLIENT.app_id) == ()


def test_closing_roblox_keeps_the_rest_of_the_flatpak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / 'proc'
    _process(proc, 101, '/app/bin/nightcap', mapped=_PLAYER, cgroup=_FLATPAK_SCOPE)
    _process(proc, 102, '/app/bin/nightcap', '--studio', mapped=_STUDIO, cgroup=_FLATPAK_SCOPE)
    signalled: list[int] = []

    def refuse(*_args: object, **_kwargs: object) -> None:
        pytest.fail('flatpak kill would close Studio too')

    def kill(pid: int, _signal: int) -> None:
        signalled.append(pid)

    monkeypatch.setattr(platform_linux, 'PROC_ROOT', proc)
    monkeypatch.setattr(platform_linux, '_run_subprocess', refuse)
    monkeypatch.setattr(platform_linux.os, 'kill', kill)
    assert platform_linux.terminate_roblox(_installed(tmp_path, LinuxClientRuntime.FLATPAK))
    assert signalled == [101]


def test_keys_come_from_its_own_player(monkeypatch: pytest.MonkeyPatch) -> None:
    scanned: list[int] = []

    def scan(pid: int, **_kwargs: object) -> dict[bytes, Secrets]:
        scanned.append(pid)
        return {b'synthetic': Secrets({})}

    monkeypatch.setattr(splice_keys, 'scan_rosemary', scan)
    monkeypatch.setattr(splice_keys, 'find_rosemary_pid', lambda: 7)
    provider = splice_keys.KeyProvider(linux_client_key=LinuxClientKey.NIGHTCAP_MAC)

    monkeypatch.setattr(client_registry, 'nightcap_mac_player_pid', lambda: 101)
    assert provider._read((b'\xaa' * 32,), StopToken())  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(client_registry, 'nightcap_mac_player_pid', lambda: None)
    assert not provider._read((b'\xaa' * 32,), StopToken())  # pyright: ignore[reportPrivateUsage]
    assert scanned == [101]


def test_original_files_come_from_the_build_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _installed(tmp_path)
    data = installation.paths.data_root
    current = _add_build(data, 'v1')
    _add_build(data, 'v2')
    (data / 'current.json').write_text(json.dumps({'payload_path': 'payloads/v1'}))
    monkeypatch.setattr(
        platform_linux, 'get_selected_linux_client_installation', lambda: installation
    )
    monkeypatch.setattr(platform_targets.paths, 'USER_HOME', tmp_path)
    monkeypatch.delenv('XDG_DATA_HOME', raising=False)

    binary = fflag_static.detect_client_binary()
    assert binary is not None
    assert (binary.client, binary.path) == ('nightcap-mac', current / 'MacOS/RobloxPlayer')
    assert platform_linux.find_roblox_resource_dirs() == [data / 'mods/files']
    original = platform_targets.read_current_platform_original_asset
    assert original('content/a.png', data / 'mods/files') == b'v1'


@pytest.mark.parametrize('payload', ['../elsewhere', '/elsewhere', None])
def test_build_outside_its_folder_is_refused(tmp_path: Path, payload: str | None) -> None:
    _add_build(tmp_path / 'elsewhere', 'v1')
    data = tmp_path / 'nightcap'
    data.mkdir()
    (data / 'current.json').write_text(json.dumps({'payload_path': payload}))
    assert client_registry.nightcap_mac_bundle(data) is None


@pytest.mark.parametrize('runtime', [LinuxClientRuntime.NATIVE, LinuxClientRuntime.FLATPAK])
def test_clear_cache_keeps_everything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: LinuxClientRuntime
) -> None:
    installation = _installed(tmp_path, runtime)
    home = (
        tmp_path
        if runtime is LinuxClientRuntime.NATIVE
        else tmp_path / '.var/app/io.github.CoderDayton.nightcap-mac'
    )
    roblox = home / 'Library/Roblox'
    temporary = installation.paths.cache_root / 'player/rbx-storage'
    cached = [roblox / 'rbx-storage.db', roblox / 'rbx-storage.db-wal', roblox / 'rbx-storage/a']
    cached.append(temporary / 'a')
    kept = [
        roblox / 'GlobalBasicSettings_13.xml',
        installation.paths.cache_root / 'studio/rbx-storage/a',
        installation.paths.data_root / 'auth/sign-in',
        installation.paths.data_root / 'mods/files/content/a.png',
        installation.paths.data_root / 'payloads/v1/a',
    ]
    for path in (*cached, *kept):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('content')

    monkeypatch.setattr(platform_linux, 'PROC_ROOT', tmp_path / 'proc')
    monkeypatch.setattr(platform_linux, 'APP_CACHE_DIR', tmp_path / 'no-fleasion-cache')
    monkeypatch.setattr(
        platform_linux, 'get_selected_linux_client_installation', lambda: installation
    )
    assert platform_linux.delete_cache().complete
    assert not any(path.exists() for path in cached)
    assert all(path.exists() for path in kept)
    assert platform_linux.find_linux_global_settings_dirs() == [roblox]
