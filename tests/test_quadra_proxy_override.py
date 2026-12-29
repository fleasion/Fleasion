"""Finding and starting Quadra without touching its settings, and undoing what 2.5.1 did."""

from __future__ import annotations

import json
import os
import shutil
import tomllib
from pathlib import Path
from typing import cast

import pytest

from fleasion.utils.linux import desktop as platform_linux
from fleasion.utils.linux.clients import launch_wrapper, quadra_proxy_override
from fleasion.utils.linux.client_registry import (
    QUADRA_CLIENT,
    LinuxClientInstallation,
    detect_installed_clients,
    rosemary_guest_home,
)
from fleasion.utils.linux.client_keys import LinuxClientKey
from tests.launcher_fakes import add_old_quadra_entries

PROXY_A = 'http://127.0.0.1:58443'
PROXY_B = 'http://127.0.0.1:58444'


def _settings(path: Path) -> dict[str, object]:
    result: object = tomllib.loads(path.read_text(encoding='utf-8'))
    assert isinstance(result, dict)
    return cast('dict[str, object]', result)


def _variables(path: Path) -> list[dict[str, object]]:
    raw = _settings(path).get('environment_variables', [])
    assert isinstance(raw, list)
    assert all(isinstance(entry, dict) for entry in cast('list[object]', raw))
    return cast('list[dict[str, object]]', raw)


def _write_settings(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '''# User choices must be preserved
runner = 'Butter: Rosemary official'
prefix = 'Quadra'
launch_wrapper = ''

[[environment_variables]]
name = 'CUSTOM'
value = 'original'
enabled = true

[[environment_variables]]
name = 'HTTPS_PROXY'
value = 'http://user.example:1234'
enabled = false

[[environment_variables]]
name = 'ROSEMARY_ENVIRON'
value = "CUSTOM\\nLANG"
enabled = true
''', encoding='utf-8',
    )


def _make_quadra_home(
    home: Path, bundle_name: str = 'RobloxPlayer.app',
) -> tuple[Path, Path]:
    bundle = home / '.local/share/quadra/roblox' / bundle_name
    binary = bundle / 'Contents/MacOS/RobloxPlayer'
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b'Mach-O')
    cert = bundle / 'Contents/Resources/ssl/cacert.pem'
    cert.parent.mkdir(parents=True)
    cert.write_text('CA', encoding='utf-8')
    runner_dir = home / '.var/app/io.github.microlift.butter/data/butter/runners/rosemary-v0.5.0-official'
    rosemary = runner_dir / 'bin/rosemary'
    rosemary.parent.mkdir(parents=True)
    rosemary.write_bytes(b'binary')
    rosemary.chmod(0o755)
    (runner_dir / 'runner.toml').write_text('''name = 'Rosemary official'
executable = 'bin/rosemary'
''')
    config = home / '.config/quadra/config.toml'
    _write_settings(config)
    desktop = home / '.local/share/applications/org.quadrahq.Quadra.RobloxLinks.desktop'
    desktop.parent.mkdir(parents=True)
    program = home / 'bin/Quadra.AppImage'
    program.parent.mkdir()
    program.write_bytes(b'AppImage')
    desktop.write_text(f'[Desktop Entry]\nType=Application\nExec={program} --roblox %u\n')
    return bundle, rosemary


def test_quadras_environment_variables_roundtrip(tmp_path: Path) -> None:
    config = tmp_path / 'quadra/config.toml'
    state = tmp_path / 'fleasion/quadra-override.json'
    _write_settings(config)
    original = _settings(config)
    add_old_quadra_entries(PROXY_A, config, state)
    current = _variables(config)
    assert len(current) == 12
    by_name = {str(entry['name']): entry for entry in current if entry['enabled'] is True}
    assert by_name['HTTPS_PROXY']['value'] == PROXY_A
    assert by_name['no_proxy']['value'] == 'localhost,127.0.0.1,::1'
    assert by_name['ROSEMARY_ENVIRON']['value'] == 'CUSTOM\nLANG\n' + '\n'.join(
        ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy',
         'https_proxy', 'all_proxy', 'NO_PROXY', 'no_proxy')
    )
    assert quadra_proxy_override.clear(config, state)
    assert _settings(config) == original
    assert not state.exists()




def test_empty_array_quadras_default_settings_are_restored(tmp_path: Path) -> None:
    config = tmp_path / 'quadra/config.toml'
    state = tmp_path / 'fleasion/state.json'
    config.parent.mkdir()
    config.write_text("runner = 'Quadra'\nenvironment_variables = []\n")
    original = _settings(config)
    add_old_quadra_entries(PROXY_A, config, state)
    assert len(_variables(config)) == 9
    assert quadra_proxy_override.clear(config, state)
    assert _settings(config) == original
    assert 'environment_variables = []' in config.read_text()


def test_missing_environment_variables_are_restored(tmp_path: Path) -> None:
    config = tmp_path / 'quadra/config.toml'
    state = tmp_path / 'fleasion/state.json'
    config.parent.mkdir()
    config.write_text("runner = 'Quadra'\n")
    original = _settings(config)
    add_old_quadra_entries(PROXY_A, config, state)
    assert len(_variables(config)) == 9
    assert quadra_proxy_override.clear(config, state)
    assert _settings(config) == original

def test_user_changes_to_old_entries_survive(tmp_path: Path) -> None:
    config = tmp_path / 'config.toml'
    state = tmp_path / 'state.json'
    _write_settings(config)
    add_old_quadra_entries(PROXY_B, config, state)
    assert any(row['value'] == PROXY_B for row in _variables(config))
    source = config.read_text()
    # A replacement value manually adjusted by the user is no longer owned by Fleasion.
    source = source.replace(PROXY_B, 'http://user-proxy.invalid:8000', 1)
    source += '\n# Additional unrelated user setting\n'
    config.write_text(source)
    assert quadra_proxy_override.clear(config, state)
    result = _variables(config)
    assert any(row.get('value') == 'http://user-proxy.invalid:8000' for row in result)
    assert any(row.get('name') == 'CUSTOM' for row in result)
    assert not state.exists()


def test_old_entries_stay_when_the_files_cannot_be_trusted(tmp_path: Path) -> None:
    config = tmp_path / 'config.toml'
    state = tmp_path / 'state.json'
    _write_settings(config)
    add_old_quadra_entries(PROXY_A, config, state)
    written, record = config.read_text(), state.read_text()

    config.write_text('this is invalid TOML = [')
    assert not quadra_proxy_override.clear(config, state)
    assert config.read_text() == 'this is invalid TOML = ['

    config.write_text(written)
    state.write_text(json.dumps({'invalid': True}))
    assert not quadra_proxy_override.clear(config, state)

    state.unlink()
    state.symlink_to(config)
    assert not quadra_proxy_override.clear(config, state)

    state.unlink()
    link = tmp_path / 'link.toml'
    link.symlink_to(config)
    state.write_text(record.replace(str(config), str(link)))
    assert not quadra_proxy_override.clear(link, state)
    assert config.read_text() == written


@pytest.mark.parametrize(('bundle_name', 'other_bundle_valid'), [
    ('RobloxPlayer.app', None),
    ('Roblox.app', None),
    ('RobloxPlayer.app', True),
    ('Roblox.app', False),
])
def test_quadra_auto_detection_and_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    bundle_name: str, other_bundle_valid: bool | None,
) -> None:
    bundle, rosemary = _make_quadra_home(tmp_path, bundle_name)
    if other_bundle_valid is True:
        shutil.copytree(bundle, bundle.with_name('Roblox.app'))
    elif other_bundle_valid is False:
        bundle.with_name('RobloxPlayer.app').mkdir()

    def find_launcher(name: str) -> str | None:
        return '/usr/bin/gtk-launch' if name == 'gtk-launch' else None

    monkeypatch.setattr('fleasion.utils.linux.client_registry.shutil.which', find_launcher)
    proc = tmp_path / 'proc'
    proc.mkdir()
    installed = detect_installed_clients(
        home=tmp_path, environ={}, which=lambda _name: None, proc_root=proc,
    )
    assert len(installed) == 1
    installation = installed[0]
    assert installation.key == 'quadra'
    assert installation.executable == rosemary
    assert installation.app_bundle == bundle
    assert installation.quadra_launcher
    assert installation.desktop_launcher
    assert installation.launch_command('roblox-player:test', require_inherited_environment=True) == [
        '/usr/bin/gtk-launch', 'org.quadrahq.Quadra.RobloxLinks', 'roblox-player:test',
    ]
    assert rosemary_guest_home(installation, environ={}) == (
        tmp_path / '.local/share/quadra/prefix/root/Users' / tmp_path.name
    )


@pytest.mark.parametrize('has_old_entries', [False, True])
def test_env_proxy_never_writes_quadras_settings(
    has_old_entries: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle, rosemary = _make_quadra_home(tmp_path)
    config = tmp_path / '.config/quadra/config.toml'
    state = tmp_path / 'fleasion/quadra-state.json'
    nutmeg_config = tmp_path / '.config/nutmeg/config.json'
    installation = LinuxClientInstallation(
        QUADRA_CLIENT, QUADRA_CLIENT.paths(home=tmp_path),
        rosemary, bundle, desktop_launcher=True,
    )
    monkeypatch.setattr(platform_linux, '_installation_for_client_key', {
        LinuxClientKey.QUADRA: installation,
    }.get)
    monkeypatch.setattr(platform_linux, 'get_selected_linux_client_installation', lambda: installation)
    monkeypatch.setattr(platform_linux, 'QUADRA_CONFIG_PATH', config)
    monkeypatch.setattr(platform_linux, 'QUADRA_PROXY_OVERRIDE_STATE', state)
    monkeypatch.setattr(platform_linux, 'NUTMEG_CONFIG_PATH', nutmeg_config)
    monkeypatch.setattr(platform_linux, 'NUTMEG_PROXY_OVERRIDE_STATE', tmp_path / 'nutmeg.json')
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(platform_linux, '_active_rosemary_proxy_url', None)
    original, modified = _settings(config), config.stat().st_mtime_ns
    if has_old_entries:
        add_old_quadra_entries(PROXY_B, config, state)

    assert platform_linux.set_linux_client_env_proxy_override(PROXY_A, client_key=LinuxClientKey.QUADRA)
    assert platform_linux._active_rosemary_proxy_url == PROXY_A  # pyright: ignore[reportPrivateUsage]
    assert _settings(config) == original
    assert platform_linux.clear_linux_client_env_proxy_override(client_key=LinuxClientKey.QUADRA)

    assert _settings(config) == original
    assert has_old_entries or config.stat().st_mtime_ns == modified
    assert not state.exists()
    assert not nutmeg_config.exists()


def test_entries_that_quadra_wrote_back_are_removed(tmp_path: Path) -> None:
    config = tmp_path / 'config.toml'
    _write_settings(config)
    original = _settings(config)
    # Two sessions, whose records are both gone
    for proxy in (PROXY_A, PROXY_B):
        add_old_quadra_entries(proxy, config, tmp_path / 'state.json')
    quadra_proxy_override.remove_unrecorded(config)
    assert _settings(config) == original


@pytest.mark.parametrize('change', [
    (PROXY_A, 'http://my.proxy:8080'), ('enabled = true', 'enabled = false'), ('no_proxy"', 'other"'),
])
def test_entries_that_are_not_all_ours_stay(change: tuple[str, str], tmp_path: Path) -> None:
    config = tmp_path / 'config.toml'
    config.write_text('environment_variables = []\n')
    add_old_quadra_entries(PROXY_A, config, tmp_path / 'state.json')
    config.write_text(config.read_text().replace(*change, 1))
    before = config.read_text()
    quadra_proxy_override.remove_unrecorded(config)
    assert config.read_text() == before


@pytest.mark.parametrize('has_wrapper', [False, True])
def test_a_missing_launch_wrapper_is_reported(
    has_wrapper: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle, rosemary = _make_quadra_home(tmp_path)
    config = tmp_path / '.config/quadra/config.toml'
    assert not has_wrapper or launch_wrapper.install(LinuxClientKey.QUADRA, config)
    installation = LinuxClientInstallation(
        QUADRA_CLIENT, QUADRA_CLIENT.paths(home=tmp_path), rosemary, bundle, desktop_launcher=True,
    )
    monkeypatch.setattr(platform_linux, 'get_selected_linux_client_installation', lambda: installation)
    monkeypatch.setattr(platform_linux, 'QUADRA_CONFIG_PATH', config)
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(platform_linux, '_active_rosemary_proxy_url', None)
    file = Path(os.environ['XDG_RUNTIME_DIR'], 'fleasion-quadra')

    assert platform_linux.set_linux_client_env_proxy_override(PROXY_A)
    assert f'https_proxy={PROXY_A}' in file.read_text().splitlines()
    assert launch_wrapper.pending == (set() if has_wrapper else {LinuxClientKey.QUADRA})
    assert platform_linux.clear_linux_client_env_proxy_override()
    assert not file.exists()


def test_quadra_launch_uses_launcher_not_raw_rosemary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle, rosemary = _make_quadra_home(tmp_path)
    installation = LinuxClientInstallation(
        QUADRA_CLIENT, QUADRA_CLIENT.paths(home=tmp_path),
        rosemary, bundle, desktop_launcher=True,
    )

    def find_launcher(name: str) -> str | None:
        return '/usr/bin/gtk-launch' if name == 'gtk-launch' else None

    launches: list[tuple[list[str], dict[str, str] | None]] = []

    def record_launch(command: list[str], **kwargs: object) -> None:
        environment: object = kwargs.get('extra_env')
        assert environment is None or isinstance(environment, dict)
        launches.append((command, cast('dict[str, str] | None', environment)))

    monkeypatch.setattr('fleasion.utils.linux.client_registry.shutil.which', find_launcher)
    monkeypatch.setattr(platform_linux, 'get_selected_linux_client_installation', lambda: installation)
    monkeypatch.setattr(platform_linux, '_standard_user_popen', record_launch)
    monkeypatch.setattr(platform_linux, '_active_rosemary_proxy_url', PROXY_A)
    assert platform_linux.launch_as_standard_user('roblox-player:test')
    assert launches[0][0] == [
        '/usr/bin/gtk-launch', 'org.quadrahq.Quadra.RobloxLinks', 'roblox-player:test',
    ]
    env = launches[0][1]
    assert env is not None

    # Quadra downloads Roblox itself, so only the Player may go through the proxy
    assert list(env) == ['ROSEMARY_ENVIRON']
    guest = env['ROSEMARY_ENVIRON'].splitlines()
    assert f'https_proxy={PROXY_A}' in guest
    assert 'no_proxy=localhost,127.0.0.1,::1' in guest


def test_quadra_rosemary_default_prefix_is_rosemarys_own(tmp_path: Path) -> None:
    bundle, rosemary = _make_quadra_home(tmp_path)
    config = tmp_path / '.config/quadra/config.toml'
    config.write_text(config.read_text().replace("prefix = 'Quadra'", "prefix = 'Rosemary default'"))
    installation = LinuxClientInstallation(
        QUADRA_CLIENT, QUADRA_CLIENT.paths(home=tmp_path),
        rosemary, bundle, desktop_launcher=True,
    )
    assert rosemary_guest_home(installation, environ={}) == (
        tmp_path / '.local/share/rosemary/prefixes/default/root/Users' / tmp_path.name
    )
