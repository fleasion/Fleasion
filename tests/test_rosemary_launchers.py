"""Quadra, Nutmeg and Butter settings decide which prefix and runner are used."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from fleasion.utils.linux import client_registry as registry, desktop as platform_linux
from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.linux.clients import butter, nutmeg, quadra
from fleasion.utils.linux.clients.rosemary import RosemaryPrefix, process_prefix
from tests.launcher_fakes import add_old_quadra_entries

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fleasion.utils.linux.client_registry import LinuxClientInstallation

DATA = '.local/share'


def _bundle(path: Path) -> Path:
    for name in ('Contents/MacOS/RobloxPlayer', 'Contents/Resources/ssl/cacert.pem'):
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_bytes(b'x')
    return path


def _program(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'x')
    path.chmod(0o755)
    return path


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def _quadra(home: Path, settings: str = '') -> Path:
    _write(home / '.config/quadra/config.toml', settings)
    _program(home / DATA / 'quadra/rosemary/v0.5.0/Rosemary/bin/rosemary')
    return _bundle(home / DATA / 'quadra/roblox/RobloxPlayer.app')


def _nutmeg(home: Path) -> Path:
    program = _program(home / 'bin/nutmeg')
    _write(
        home / DATA / 'applications' / nutmeg.NUTMEG_DESKTOP_ID,
        f'[Desktop Entry]\nExec={program} launch %u\n',
    )
    return _bundle(home / DATA / 'nutmeg/versions/version-a-x86_64/Roblox.app')


def _player(proc: Path, pid: int, bundle: Path, ticks: int, environ: Mapping[str, str]) -> None:
    folder = proc / str(pid)
    folder.mkdir(parents=True)
    (folder / 'cmdline').write_bytes(f'/opt/rosemary\0run\0{bundle}\0'.encode())
    (folder / 'stat').write_text(f'{pid} (Main) ' + ' '.join(['S', *['0'] * 18, str(ticks)]))
    (folder / 'environ').write_bytes(
        b''.join(f'{name}={value}\0'.encode() for name, value in environ.items())
    )


def _detect(
    home: Path, *, app_path: Path | None = None
) -> dict[LinuxClientKey, LinuxClientInstallation]:
    (home / 'proc').mkdir(exist_ok=True)
    found = registry.detect_installed_clients(
        home=home,
        environ={},
        which=lambda _name: None,
        proc_root=home / 'proc',
        rosemary_app_path=app_path,
    )
    return {item.key: item for item in found}


#
# Prefixes
#


@pytest.mark.parametrize(
    ('settings', 'expected'),
    [
        ('', 'quadra/prefix'),
        ('prefix = "Quadra"', 'quadra/prefix'),
        ('prefix = "Rosemary default"', 'rosemary/prefixes/default'),
        ('prefix = "Alt account"', 'quadra/prefixes/Alt account'),
        # Quadra falls back to its own prefix for a deleted or unusable name
        ('prefix = "Deleted"', 'quadra/prefix'),
        ('prefix = "../rosemary"', 'quadra/prefix'),
        ('not toml', 'quadra/prefix'),
    ],
)
def test_quadra_prefix_names_resolve_like_quadra_does(
    tmp_path: Path, settings: str, expected: str
) -> None:
    _quadra(tmp_path, settings)
    (tmp_path / DATA / 'quadra/prefixes/Alt account').mkdir(parents=True)
    assert quadra.configured_prefix(tmp_path, {}) == RosemaryPrefix(tmp_path / DATA / expected)


def test_quadra_environment_variables_outrank_its_prefix(tmp_path: Path) -> None:
    variable = '[[environment_variables]]\nname = "{}"\nvalue = "{}"\nenabled = {}\n'
    _quadra(
        tmp_path,
        variable.format('ROSEMARY_PREFIX', tmp_path / 'mine', 'true')
        + variable.format('ROSEMARY_PREFIX', tmp_path / 'ignored', 'false')
        + variable.format('ROSEMARY_PREFIX_HOME', 'host', 'true'),
    )
    assert quadra.configured_prefix(tmp_path, {}) == RosemaryPrefix(
        tmp_path / 'mine', host_home=True
    )


def test_inherited_prefix_only_applies_to_rosemarys_default(tmp_path: Path) -> None:
    environ = {'ROSEMARY_PREFIX': str(tmp_path / 'inherited')}
    _quadra(tmp_path, 'prefix = "Rosemary default"')
    assert quadra.configured_prefix(tmp_path, environ) == RosemaryPrefix(tmp_path / 'inherited')
    _quadra(tmp_path, 'prefix = "Quadra"')
    assert quadra.configured_prefix(tmp_path, environ) == RosemaryPrefix(
        tmp_path / DATA / 'quadra/prefix'
    )
    _nutmeg(tmp_path)
    assert nutmeg.configured_prefix(tmp_path, environ) == RosemaryPrefix(
        tmp_path / DATA / 'nutmeg/prefix'
    )


def test_nutmeg_uses_the_settings_of_a_borrowed_butter_bottle(tmp_path: Path) -> None:
    bottle = tmp_path / DATA / 'butter/bottles/games'
    _write(bottle / 'bottle.toml', 'name = "Games"\nprefix_home = "host"\n')
    _write(
        tmp_path / '.config/nutmeg/config.json', json.dumps({'prefix_path': str(bottle / 'prefix')})
    )
    assert nutmeg.configured_prefix(tmp_path, {}) == RosemaryPrefix(
        bottle / 'prefix', host_home=True
    )


def test_a_butter_bottle_can_name_its_prefix_or_have_none(tmp_path: Path) -> None:
    prefix = tmp_path / 'games/pfx'
    bottles = tmp_path / DATA / 'butter/bottles'
    _write(bottles / 'steam/bottle.toml', f'prefix = "{prefix}"\nprefix_home = "host"\n')
    _write(bottles / 'bare/bottle.toml', 'unprefixed = true\n')
    assert [bottle.prefix.path for bottle in butter.bottles(tmp_path, {})] == [prefix]

    _write(tmp_path / '.config/nutmeg/config.json', json.dumps({'prefix_path': str(prefix)}))
    assert nutmeg.configured_prefix(tmp_path, {}) == RosemaryPrefix(prefix, host_home=True)


def test_guest_home_follows_the_folder_that_exists(tmp_path: Path) -> None:
    prefix = RosemaryPrefix(tmp_path / 'prefix')
    users = tmp_path / 'prefix/root/Users'
    home = tmp_path / 'renamed-home'
    assert prefix.guest_home(home) == users / 'renamed-home'
    (users / 'Shared').mkdir(parents=True)
    (users / 'account-name').mkdir()
    assert prefix.guest_home(home) == users / 'account-name'


def test_running_player_prefix_outranks_changed_settings(tmp_path: Path) -> None:
    bundle = _quadra(tmp_path, 'prefix = "Quadra"')
    _player(tmp_path / 'proc', 10, bundle, 5, {'ROSEMARY_PREFIX': str(tmp_path / 'in-use')})
    installation = _detect(tmp_path)[LinuxClientKey.QUADRA]
    assert registry.rosemary_prefix_configuration(installation, environ={}) == (
        tmp_path / 'in-use',
        False,
    )


def test_process_without_a_named_prefix_uses_rosemarys_default(tmp_path: Path) -> None:
    _player(tmp_path / 'proc', 10, tmp_path, 5, {'HOME': str(tmp_path)})
    _player(tmp_path / 'proc', 11, tmp_path, 5, {'ROSEMARY_PREFIX': 'off'})
    assert process_prefix(tmp_path / 'proc/10', tmp_path) == RosemaryPrefix(
        tmp_path / DATA / 'rosemary/prefixes/default'
    )
    assert process_prefix(tmp_path / 'proc/11', tmp_path) is None
    assert process_prefix(tmp_path / 'proc/12', tmp_path) is None


#
# Installations
#


def test_every_launcher_is_its_own_client(tmp_path: Path) -> None:
    quadra_bundle, nutmeg_bundle = _quadra(tmp_path), _nutmeg(tmp_path)
    own = _bundle(tmp_path / 'Games/Roblox.app')
    found = _detect(tmp_path, app_path=own)
    assert {key: item.app_bundle for key, item in found.items()} == {
        LinuxClientKey.QUADRA: quadra_bundle,
        LinuxClientKey.NUTMEG: nutmeg_bundle,
        LinuxClientKey.ROSEMARY: own,
    }


def test_configured_bundle_of_a_launcher_is_not_a_second_client(tmp_path: Path) -> None:
    bundle = _quadra(tmp_path)
    assert list(_detect(tmp_path, app_path=bundle)) == [LinuxClientKey.QUADRA]


def test_newest_quadra_runner_is_compared_by_number(tmp_path: Path) -> None:
    _quadra(tmp_path)
    newest = _program(tmp_path / DATA / 'quadra/rosemary/v0.10.0/Rosemary/bin/rosemary')
    assert _detect(tmp_path)[LinuxClientKey.QUADRA].executable == newest
    _quadra(tmp_path, 'runner = "Quadra v0.5.0"')
    pinned = tmp_path / DATA / 'quadra/rosemary/v0.5.0/Rosemary/bin/rosemary'
    assert _detect(tmp_path)[LinuxClientKey.QUADRA].executable == pinned


def test_nutmeg_starts_the_build_it_recorded(tmp_path: Path) -> None:
    current = _nutmeg(tmp_path)
    _bundle(tmp_path / DATA / 'nutmeg/versions/version-z-x86_64/Roblox.app')
    _write(
        tmp_path / DATA / 'nutmeg/installed.json',
        json.dumps({'guid': 'version-a', 'arch': 'x86_64'}),
    )
    assert _detect(tmp_path)[LinuxClientKey.NUTMEG].app_bundle == current


def test_deleted_appimage_no_longer_launches(tmp_path: Path) -> None:
    _nutmeg(tmp_path)
    assert _detect(tmp_path)[LinuxClientKey.NUTMEG].desktop_launcher
    (tmp_path / 'bin/nutmeg').unlink()
    assert not _detect(tmp_path)


#
# Selection
#


def _handler(monkeypatch: pytest.MonkeyPatch, *handlers: str) -> None:
    def query(**_kwargs: object) -> tuple[str, ...]:
        return handlers

    monkeypatch.setattr(registry, 'query_default_roblox_handlers', query)


def test_auto_follows_the_launcher_that_opens_roblox_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _quadra(tmp_path)
    _nutmeg(tmp_path)
    found = tuple(_detect(tmp_path).values())
    for client in (registry.QUADRA_CLIENT, registry.NUTMEG_CLIENT):
        _handler(monkeypatch, client.desktop_id)
        selected = registry.select_linux_client(installed=found, running_client_starts={})
        assert selected is not None
        assert selected.client is client


def test_auto_prefers_a_signed_in_client_when_nothing_else_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ('ROSEMARY_PREFIX', 'ROSEMARY_PREFIX_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME'):
        monkeypatch.delenv(name, raising=False)
    _handler(monkeypatch)
    _quadra(tmp_path)
    _nutmeg(tmp_path)
    found = _detect(tmp_path)
    installed = tuple(found.values())
    assert (
        registry.select_linux_client(installed=installed, running_client_starts={})
        is found[LinuxClientKey.QUADRA]
    )
    store = registry.linux_client_cookie_store(found[LinuxClientKey.NUTMEG])
    assert store is not None
    _write(store, 'cookies')
    assert (
        registry.select_linux_client(installed=installed, running_client_starts={})
        is found[LinuxClientKey.NUTMEG]
    )


def test_auto_tells_running_launchers_apart(tmp_path: Path) -> None:
    quadra_bundle, nutmeg_bundle = _quadra(tmp_path), _nutmeg(tmp_path)
    proc = tmp_path / 'proc'
    _player(proc, 10, quadra_bundle, 5, {})
    _player(proc, 11, nutmeg_bundle, 9, {})
    found = tuple(_detect(tmp_path).values())
    assert registry.find_running_client_starts(found, proc_root=proc) == {'quadra': 5, 'nutmeg': 9}
    selected = registry.select_linux_client(installed=found, proc_root=proc)
    assert selected is not None
    assert selected.key is LinuxClientKey.NUTMEG


def test_saved_rosemary_choice_still_means_any_launcher(tmp_path: Path) -> None:
    _quadra(tmp_path)
    found = tuple(_detect(tmp_path).values())
    assert registry.select_linux_client('rosemary', installed=found) is found[0]
    assert registry.select_linux_client('nutmeg', installed=found) is None


def test_prefix_setting_only_bypasses_a_launcher_with_another_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ('ROSEMARY_PREFIX', 'ROSEMARY_PREFIX_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME'):
        monkeypatch.delenv(name, raising=False)
    _quadra(tmp_path, 'prefix = "Rosemary default"')
    program = _program(tmp_path / 'bin/quadra')
    _write(
        tmp_path / DATA / 'applications' / quadra.QUADRA_LINKS_DESKTOP_ID,
        f'[Desktop Entry]\nExec={program} --roblox %u\n',
    )
    found = tuple(_detect(tmp_path).values())

    def detect(**_kwargs: object) -> tuple[LinuxClientInstallation, ...]:
        return found

    monkeypatch.setattr(platform_linux, 'detect_installed_clients', detect)
    for prefix, launches in (('rosemary/prefixes/default/', True), ('quadra/prefix', False)):
        monkeypatch.setattr(
            platform_linux, '_rosemary_prefix_path', f'{tmp_path / DATA}/{prefix}'
        )
        assert platform_linux.linux_client_installations()[0].desktop_launcher is launches


#
# Flatpak copies
#


def test_quadra_flatpak_is_found_and_cleaned_of_old_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = tmp_path / '.var/app' / quadra.QUADRA_APP_ID
    _bundle(sandbox / 'data/quadra/roblox/RobloxPlayer.app')
    _program(sandbox / 'data/quadra/rosemary/v1/Rosemary/bin/rosemary')
    settings = _write(sandbox / 'config/quadra/config.toml', 'prefix = "Quadra"\n')
    original = settings.read_text()

    installation = _detect(tmp_path)[LinuxClientKey.QUADRA]
    assert installation.flatpak_config == settings
    assert registry.rosemary_prefix_configuration(installation, environ={}) == (
        sandbox / 'data/quadra/prefix',
        False,
    )

    state = tmp_path / 'state.json'
    monkeypatch.setattr(platform_linux, 'USER_HOME', tmp_path)
    monkeypatch.setattr(platform_linux, 'QUADRA_PROXY_OVERRIDE_STATE', state)
    monkeypatch.setattr(platform_linux, 'QUADRA_CONFIG_PATH', tmp_path / '.config/quadra/config.toml')
    monkeypatch.setattr(platform_linux, 'NUTMEG_PROXY_OVERRIDE_STATE', tmp_path / 'nutmeg.json')
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    add_old_quadra_entries('http://127.0.0.1:9999', settings, state)
    assert 'HTTPS_PROXY' in settings.read_text()
    assert platform_linux.clear_linux_client_env_proxy_override(client_key=LinuxClientKey.QUADRA)
    assert settings.read_text().strip() == original.strip()
    assert not state.exists()
