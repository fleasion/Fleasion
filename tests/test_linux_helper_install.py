"""Installing the Linux helper, noticing one that needs an update, and repairing ownership."""

from __future__ import annotations

import os
import shutil
import stat
from typing import TYPE_CHECKING, Never, cast

import pytest

pytest.importorskip('pwd', reason='Linux helper tests require the POSIX pwd module')

from fleasion import linux_proxy_helper_daemon as daemon
from fleasion.utils.linux import proxy_helper

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


_SLEEP = shutil.which('sleep')


class _System:
    """A folder that stands in for the system folders the helper is installed into."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.source = root / 'linux_proxy_helper_daemon.py'
        self.source.write_text('print("new")\n', encoding='utf-8')
        self.config_dir = root / 'Fleasion'
        self.config_dir.mkdir()
        self.wrapper = root / 'libexec' / 'helper'
        self.script = root / 'libexec' / 'helper.py'
        self.metadata = root / 'libexec' / 'helper.json'
        policy = root / 'polkit' / 'helper.policy'
        legacy_policy = root / 'legacy' / 'helper.policy'

        for module in (daemon, proxy_helper):
            monkeypatch.setattr(module, 'INSTALLED_HELPER_PATH', self.wrapper)
            monkeypatch.setattr(module, 'INSTALLED_HELPER_SCRIPT_PATH', self.script)
            monkeypatch.setattr(module, 'INSTALLED_HELPER_METADATA_PATH', self.metadata)
            monkeypatch.setattr(module, 'POLKIT_POLICY_PATH', policy)
            monkeypatch.setattr(module, 'LEGACY_POLKIT_POLICY_PATH', legacy_policy)
        monkeypatch.setattr(proxy_helper, 'CONFIG_DIR', self.config_dir)
        monkeypatch.setattr(
            proxy_helper, 'HELPER_UPDATE_DECLINED_FILE', self.config_dir / 'declined'
        )
        monkeypatch.setattr(proxy_helper, '_force_source_helper_for_session', False)
        monkeypatch.setattr(proxy_helper, '_source_helper_path', lambda: self.source)
        monkeypatch.setattr(proxy_helper, '_is_trusted_installed_helper', self.wrapper.exists)
        monkeypatch.setattr(proxy_helper.shutil, 'which', _which)
        monkeypatch.setattr(daemon.os, 'chown', _do_nothing)

        self.commands: list[list[str]] = []
        monkeypatch.setattr(proxy_helper, '_run_host_command', self._run_installer)

    def _run_installer(self, command: list[str], **_kwargs: object) -> object:
        """Run the daemon's installer in place of the command that would ask for a password."""
        self.commands.append(command)
        details = self.install()
        return proxy_helper.subprocess.CompletedProcess(command, 0 if details['ok'] else 1, '{}')

    def install(self) -> dict[str, object]:
        install = cast(
            'Callable[[str], dict[str, object]]', vars(daemon)['_install_privileged_helper']
        )
        return install(str(self.source))

    def raise_helper_version(self) -> None:
        for module in (daemon, proxy_helper):
            version = module.HELPER_METADATA_VERSION + 1
            self.monkeypatch.setattr(module, 'HELPER_METADATA_VERSION', version)

    def belongs_to_root(self, *paths: Path) -> None:
        def is_left_by_root(path: Path) -> bool:
            return path in paths

        self.monkeypatch.setattr(proxy_helper, '_is_left_by_root', is_left_by_root)


def _do_nothing(*_args: object, **_kwargs: object) -> None:
    return None


def _which(name: str) -> str | None:
    return {'pkexec': '/usr/bin/pkexec', 'python3': '/usr/bin/python3'}.get(name)


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _System:
    return _System(tmp_path, monkeypatch)


#
# Installing
#


def test_installed_files_are_complete_and_readable(system: _System) -> None:
    assert system.install()['ok'] is True

    assert system.script.read_bytes() == system.source.read_bytes()
    assert {stat.S_IMODE(path.stat().st_mode) for path in (system.wrapper, system.script)} == {
        0o755
    }
    assert stat.S_IMODE(system.metadata.stat().st_mode) == 0o644
    assert set(system.script.parent.iterdir()) == {system.wrapper, system.script, system.metadata}


def test_interrupted_update_leaves_the_old_helper_whole(
    system: _System, monkeypatch: pytest.MonkeyPatch
) -> None:
    system.install()
    before = system.script.read_bytes()
    system.source.write_text('print("newer")\n', encoding='utf-8')

    def fail(_fd: int) -> Never:
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(daemon.os, 'fsync', fail)

    assert system.install()['ok'] is False
    assert system.script.read_bytes() == before
    assert set(system.script.parent.iterdir()) == {system.wrapper, system.script, system.metadata}


@pytest.mark.skipif(_SLEEP is None, reason='needs a program to run')
def test_update_replaces_a_helper_that_is_still_running(system: _System) -> None:
    system.script.parent.mkdir()
    shutil.copy(cast('str', _SLEEP), system.script)
    running = proxy_helper.subprocess.Popen(['sleep', '30'], executable=system.script)
    try:
        assert system.install()['ok'] is True
    finally:
        running.kill()
        running.wait()

    assert system.script.read_bytes() == system.source.read_bytes()


#
# Noticing an outdated helper
#


def test_no_update_is_offered_without_an_installed_helper(system: _System) -> None:
    assert not system.wrapper.exists()
    assert not proxy_helper.installed_helper_needs_update()


def test_an_update_is_offered_once_the_helper_version_is_raised(system: _System) -> None:
    system.install()
    assert not proxy_helper.installed_helper_needs_update()

    system.raise_helper_version()
    assert proxy_helper.installed_helper_needs_update()

    assert proxy_helper.ensure_privileged_helper_installed()
    assert not proxy_helper.installed_helper_needs_update()


def test_only_hosts_mode_replaces_a_helper_that_merely_differs(system: _System) -> None:
    system.install()
    system.source.write_text('print("newer")\n', encoding='utf-8')
    assert not proxy_helper.installed_helper_needs_update()

    assert proxy_helper.ensure_privileged_helper_installed()

    assert len(system.commands) == 1
    assert system.script.read_bytes() == system.source.read_bytes()


def test_a_helper_of_a_newer_app_is_kept(
    system: _System, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon, 'HELPER_METADATA_VERSION', daemon.HELPER_METADATA_VERSION + 1)
    system.install()

    assert not proxy_helper.installed_helper_needs_update()


@pytest.mark.parametrize(
    'metadata',
    [
        None,
        'not json',
        '{"metadata_version":1,"source_helper_needs_dispatch_flag":false,"source_sha256":"0"}',
    ],
    ids=['missing', 'damaged', 'old'],
)
def test_an_update_is_offered_for_a_helper_of_an_old_or_unknown_version(
    system: _System, metadata: str | None
) -> None:
    system.install()
    if metadata is None:
        system.metadata.unlink()
    else:
        system.metadata.write_text(metadata, encoding='utf-8')

    assert proxy_helper.installed_helper_needs_update()


@pytest.mark.parametrize('damaged', ['wrapper', 'script'])
def test_a_damaged_helper_is_installed_again(system: _System, damaged: str) -> None:
    system.install()
    cast('Path', getattr(system, damaged)).write_bytes(b'')

    assert proxy_helper.ensure_privileged_helper_installed()
    assert proxy_helper.ensure_privileged_helper_installed()

    assert len(system.commands) == 1


@pytest.mark.parametrize('obstacle', ['read-only', 'no pkexec'])
def test_no_update_is_offered_where_it_cannot_be_installed(
    system: _System, monkeypatch: pytest.MonkeyPatch, obstacle: str
) -> None:
    system.install()
    system.raise_helper_version()
    if obstacle == 'read-only':
        monkeypatch.setattr(
            proxy_helper, '_persistent_helper_install_path_is_read_only', lambda: True
        )
    else:
        monkeypatch.setattr(proxy_helper.shutil, 'which', _do_nothing)

    assert not proxy_helper.installed_helper_needs_update()


@pytest.mark.usefixtures('system')
def test_a_declined_update_is_remembered_for_that_version_only() -> None:
    assert not proxy_helper.helper_update_declined('2.6.0')

    proxy_helper.decline_helper_update('2.6.0')

    assert proxy_helper.helper_update_declined('2.6.0')
    assert not proxy_helper.helper_update_declined('2.6.1')


#
# Files that running Fleasion as root left behind
#


def test_files_left_by_root_are_repaired_through_the_installer(system: _System) -> None:
    system.install()
    cached = system.config_dir / 'cache' / 'asset'
    cached.parent.mkdir()
    cached.touch()
    system.belongs_to_root(cached)

    assert proxy_helper.ensure_privileged_helper_installed()

    [command] = system.commands
    folder = command.index('--config-dir') + 1
    assert command[folder] == str(system.config_dir)


def test_sober_files_left_by_root_are_repaired_through_the_installer(
    system: _System, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system.install()
    monkeypatch.setenv('FLEASION_USER_HOME', str(tmp_path))
    sober = tmp_path / '.var/app/org.vinegarhq.Sober/data/sober'
    system.belongs_to_root(sober / 'exe' / 'ssl' / 'cacert.pem')

    assert proxy_helper.ensure_privileged_helper_installed()

    assert len(system.commands) == 1


def test_a_current_helper_starts_without_the_installer(system: _System) -> None:
    system.install()
    (system.config_dir / 'settings.json').touch()

    assert proxy_helper.ensure_privileged_helper_installed()

    assert system.commands == []


@pytest.mark.skipif(os.getuid() == 0, reason='needs files that do not belong to root')
def test_only_files_of_root_need_a_repair(tmp_path: Path) -> None:
    is_left_by_root = cast('Callable[[Path], bool]', vars(proxy_helper)['_is_left_by_root'])

    assert is_left_by_root(tmp_path) is False
    assert is_left_by_root(tmp_path / 'missing') is False
