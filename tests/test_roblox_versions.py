from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import threading
import urllib.error
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from fleasion.modifications.roblox_versions import deployment, installer, store
from fleasion.modifications.roblox_versions.deployment import (
    ChannelUnavailableError,
    Deployment,
    DeploymentClient,
    DeploymentError,
)
from fleasion.modifications.roblox_versions.installer import (
    APP_SETTINGS_XML,
    METADATA_FILENAME,
    InstallCancelledError,
    InstallError,
    InstallPhase,
    InstallProgress,
    VersionInstaller,
)
from fleasion.modifications.roblox_versions.store import (
    InstalledVersion,
    VersionSource,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

_HASH = 'version-0123456789abcdef'
_LIVE = 'https://setup.rbxcdn.com'
_AWS = 'https://setup-aws.rbxcdn.com'


def _not_found(url: str, code: int = 404) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, 'error', Message(), None)


class _FakeGet:
    """Answer URLs from a table, failing everything else with HTTP 404."""

    def __init__(self, responses: dict[str, bytes | OSError]) -> None:
        self.responses = responses
        self.requests: list[tuple[str, dict[str, str] | None]] = []

    def __call__(self, url: str, _timeout: int, headers: dict[str, str] | None) -> bytes:
        self.requests.append((url, headers))
        response = self.responses.get(url)
        if response is None:
            raise _not_found(url)
        if isinstance(response, OSError):
            raise response
        return response


class _FakeOpener:
    """Stream package bodies from a table, failing everything else."""

    def __init__(self, bodies: dict[str, bytes]) -> None:
        self.bodies = bodies
        self.opened: list[str] = []

    @contextmanager
    def __call__(self, url: str) -> Generator[io.BytesIO]:
        self.opened.append(url)
        body = self.bodies.get(url)
        if body is None:
            raise _not_found(url)
        yield io.BytesIO(body)


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as bundle:
        for name, data in members.items():
            bundle.writestr(name, data)
    return buffer.getvalue()


def _manifest(packages: dict[str, bytes]) -> bytes:
    lines = ['v0']
    for name, data in packages.items():
        lines += [name, hashlib.md5(data, usedforsecurity=False).hexdigest(), str(len(data)), '0']
    return ('\r\n'.join(lines) + '\r\n').encode()


def _player_packages() -> dict[str, bytes]:
    return {
        'RobloxApp.zip': _zip({'RobloxPlayerBeta.exe': b'player', 'RobloxPlayerBeta.dll': b'dll'}),
        'content-sky.zip': _zip({'sky512_bk.tex': b'sky'}),
        'extracontent-luapackages.zip': _zip({'Packages\\Index\\init.lua': b'return {}'}),
        'RobloxPlayerInstaller.exe': b'installer',
        'content-brand-new.zip': _zip({'new.bin': b'new'}),
    }


def _installer(
    tmp_path: Path, packages: dict[str, bytes], *, bodies: dict[str, bytes] | None = None
) -> tuple[VersionInstaller, _FakeOpener]:
    get = _FakeGet({f'{_LIVE}/{_HASH}-rbxPkgManifest.txt': _manifest(packages)})
    opener = _FakeOpener(
        bodies
        if bodies is not None
        else {f'{_LIVE}/{_HASH}-{name}': data for name, data in packages.items()}
    )
    client = DeploymentClient(get=get)
    return VersionInstaller(client, tmp_path / 'versions', opener=opener), opener


@pytest.mark.parametrize(
    'value,expected',
    [
        ('version-0123456789ABCDEF', _HASH),
        (' 0123456789abcdef ', _HASH),
        ('version-0123', None),
        ('version-0123456789abcdeg', None),
        ('../version-0123456789abcdef', None),
    ],
)
def test_version_hashes_are_normalised(value: str, expected: str | None) -> None:
    assert deployment.normalise_version_hash(value) == expected


@pytest.mark.parametrize(
    'value,expected',
    [
        ('', 'LIVE'),
        ('live', 'LIVE'),
        ('Production', 'LIVE'),
        ('ZLIVE', 'LIVE'),
        ('ZCanary', 'zcanary'),
        ('bad channel', None),
        ('../escape', None),
    ],
)
def test_channels_are_normalised(value: str, expected: str | None) -> None:
    assert deployment.normalise_channel(value) == expected


def test_non_default_channels_use_their_own_paths() -> None:
    path = '/v2/client-version/WindowsPlayer'
    assert deployment.client_version_path('LIVE') == path
    assert deployment.client_version_path('ZBeta') == f'{path}/channel/zbeta'


def test_client_version_falls_back_to_the_second_host() -> None:
    get = _FakeGet(
        {
            'https://clientsettingscdn.roblox.com/v2/client-version/WindowsPlayer': OSError('down'),
            'https://clientsettings.roblox.com/v2/client-version/WindowsPlayer': json.dumps(
                {
                    'version': '0.751.0.7511591',
                    'clientVersionUpload': 'version-DD5930AB197F4590',
                }
            ).encode(),
        }
    )

    live = DeploymentClient(get=get).client_version('production')

    assert live == deployment.ClientVersion('LIVE', '0.751.0.7511591', 'version-dd5930ab197f4590')
    # Requests skip the proxy's custom FastFlag rewriting
    assert all(headers == {'X-Fleasion-Bypass-Custom-FFlags': '1'} for _, headers in get.requests)


def test_private_channels_are_reported_as_unavailable() -> None:
    url = 'https://clientsettingscdn.roblox.com/v2/client-version/WindowsPlayer/channel/zcanary'
    get = _FakeGet({url: _not_found(url, 401)})

    with pytest.raises(ChannelUnavailableError) as raised:
        DeploymentClient(get=get).client_version('ZCanary')

    assert raised.value.channel == 'zcanary'
    assert raised.value.status == 401


@pytest.mark.parametrize(
    'payload',
    [
        b'not json',
        b'[]',
        b'{"version": "1.2"}',
        b'{"version": "0.1.0.1", "clientVersionUpload": "x"}',
    ],
)
def test_malformed_client_versions_are_rejected(payload: bytes) -> None:
    with pytest.raises(DeploymentError):
        deployment.parse_client_version(payload, 'LIVE')


def test_package_manifests_are_parsed_and_validated() -> None:
    packages = deployment.parse_package_manifest(
        'v0\nRobloxApp.zip\nABCDEF0123456789ABCDEF0123456789\n10\n20\n\n'
    )
    assert packages == [
        deployment.Package('RobloxApp.zip', 'abcdef0123456789abcdef0123456789', 10, 20)
    ]

    checksum = '0' * 32
    for text in (
        '',
        'v1\n',
        'v0\nRobloxApp.zip\n',
        f'v0\n../evil.zip\n{checksum}\n1\n1\n',
        'v0\nRobloxApp.zip\nnot-a-checksum\n1\n1\n',
        f'v0\nRobloxApp.zip\n{checksum}\n-1\n1\n',
        f'v0\nA.zip\n{checksum}\n1\n1\na.zip\n{checksum}\n1\n1\n',
    ):
        with pytest.raises(DeploymentError):
            deployment.parse_package_manifest(text)


_HISTORY = """\
New WindowsPlayer version-1111111111111111 at 1/2/2025 3:04:05 PM, file version: 0, 650, 0, 6500001...Done!
New Studio64 version-2222222222222222 at 1/2/2025 3:05:00 PM, file version: 0, 650, 0, 6500001...Done!
New WindowsPlayer version-3333333333333333 at 2/3/2025 9:00:00 AM, file version: 0, 651, 0, 6510002...Done!
New WindowsPlayer version-hidden at 2/4/2025 9:00:00 AM, file version: 0, 652, 0, 6520003...Done!
New WindowsPlayer version-1111111111111111 at 3/4/2025 1:00:00 PM, file version: 0, 650, 0, 6500001...Done!
New Client version-4444444444444444 at 2/3/2025 9:30:00 AM, file version: 0, 651, 0, 6510002...Done!
"""


def _key(build: Deployment) -> tuple[str, str]:
    return build.version_hash, build.version


def test_deploy_history_lists_each_player_build_once_newest_first() -> None:
    builds = deployment.parse_deploy_history(_HISTORY)

    assert [build.version_hash for build in builds] == [
        'version-3333333333333333',
        'version-1111111111111111',
    ]
    # A redeployed build keeps the date it first shipped
    assert builds[1].deployed_at == datetime.fromisoformat('2025-01-02T15:04:05')
    assert builds[1].version == '0.650.0.6500001'


def test_deploy_history_skips_a_mirror_without_hashes() -> None:
    hidden = 'New WindowsPlayer version-hidden at 1/2/2025 3:04:05 PM, file version: 0, 1, 0, 1'
    get = _FakeGet(
        {
            deployment.DEPLOY_HISTORY_URLS[0]: OSError('offline'),
            deployment.DEPLOY_HISTORY_URLS[1]: hidden.encode(),
        }
    )
    with pytest.raises(DeploymentError):
        DeploymentClient(get=get).deploy_history()

    get.responses[deployment.DEPLOY_HISTORY_URLS[0]] = _HISTORY.encode()
    assert len(DeploymentClient(get=get).deploy_history()) == 2


def test_deploy_history_lists_the_builds_roblox_deleted() -> None:
    old = 'New WindowsPlayer version-6666666666666666 at 2/8/2022 1:00:00 PM, file version: 0, 514, 0, 5140398'
    get = _FakeGet({deployment.DEPLOY_HISTORY_URLS[0]: f'{old}...Done!\n{_HISTORY}'.encode()})

    builds = DeploymentClient(get=get).deploy_history()

    assert [(build.version, deployment.is_downloadable(*_key(build))) for build in builds] == [
        ('0.651.0.6510002', True),
        ('0.650.0.6500001', True),
        ('0.514.0.5140398', False),
    ]


@pytest.mark.parametrize(
    'version_hash,version,expected',
    [
        (_HASH, '0.621.0.6210527', True),
        (_HASH, '0.620.0.6200463', False),
        ('version-dc1523fdf9bc49e3', '0.628.0.6280391', False),
        ('version-dc1523fdf9bc49e3', '', False),
        (_HASH, '', True),
    ],
)
def test_builds_roblox_deleted_are_not_downloadable(
    version_hash: str, version: str, expected: bool
) -> None:
    assert deployment.is_downloadable(version_hash, version) is expected


def test_live_builds_missing_from_history_are_listed_first() -> None:
    history = deployment.parse_deploy_history(_HISTORY)
    live = Deployment('version-5555555555555555', '0.653.0.1', None)

    merged = deployment.merge_deployments(history, [live, history[0]])

    assert [build.version_hash for build in merged] == [
        'version-5555555555555555',
        'version-3333333333333333',
        'version-1111111111111111',
    ]


def test_setup_files_try_each_mirror_and_remember_the_one_that_answered() -> None:
    resource = f'{_HASH}-rbxPkgManifest.txt'
    get = _FakeGet({f'{_LIVE}/{resource}': OSError('reset'), f'{_AWS}/{resource}': b'v0'})
    client = DeploymentClient(get=get)

    assert client.fetch_from_setup(resource) == b'v0'
    assert client.package_urls(_HASH, 'RobloxApp.zip')[:2] == [
        f'{_AWS}/{_HASH}-RobloxApp.zip',
        f'{_LIVE}/{_HASH}-RobloxApp.zip',
    ]


def test_builds_kept_only_in_the_shared_channel_folder_are_found() -> None:
    shared = f'{_LIVE}/channel/common'
    get = _FakeGet({f'{shared}/{_HASH}-rbxPkgManifest.txt': _manifest({'RobloxApp.zip': b'app'})})
    client = DeploymentClient(get=get)

    assert [package.name for package in client.package_manifest(_HASH)] == ['RobloxApp.zip']
    assert client.package_urls(_HASH, 'RobloxApp.zip')[0] == f'{shared}/{_HASH}-RobloxApp.zip'


def test_builds_missing_from_every_mirror_are_reported_as_missing() -> None:
    with pytest.raises(DeploymentError, match='does not exist'):
        DeploymentClient(get=_FakeGet({})).package_manifest(_HASH)


def test_install_lays_out_a_build_as_roblox_does(tmp_path: Path) -> None:
    packages = _player_packages()
    version_installer, opener = _installer(tmp_path, packages)
    phases: list[InstallProgress] = []

    target = version_installer.install(
        _HASH[len('version-') :], version='0.650.0.1', progress=phases.append
    )

    assert target == tmp_path / 'versions' / _HASH
    assert (target / 'RobloxPlayerBeta.exe').read_bytes() == b'player'
    assert (target / 'content' / 'sky' / 'sky512_bk.tex').read_bytes() == b'sky'
    assert (target / 'ExtraContent' / 'LuaPackages' / 'Packages' / 'Index' / 'init.lua').is_file()
    assert (target / 'AppSettings.xml').read_bytes() == APP_SETTINGS_XML.encode()
    metadata = json.loads((target / METADATA_FILENAME).read_text('utf-8'))
    assert metadata['version'] == '0.650.0.1'
    # Roblox's installer and unmapped packages are never downloaded
    assert not any(url.endswith(('Installer.exe', 'brand-new.zip')) for url in opener.opened)
    assert not (target / 'new.bin').exists()
    assert sorted(path.name for path in target.parent.iterdir()) == [_HASH]
    assert version_installer.is_installed(_HASH)
    assert installer.read_metadata(target)['version_hash'] == _HASH

    seen = {progress.phase for progress in phases}
    assert seen == set(InstallPhase)
    download = [progress for progress in phases if progress.phase is InstallPhase.DOWNLOAD]
    assert download[-1].done == download[-1].total > 0


def test_install_skips_a_build_that_is_already_complete(tmp_path: Path) -> None:
    version_installer, opener = _installer(tmp_path, _player_packages())
    version_installer.install(_HASH)
    opener.opened.clear()

    version_installer.install(_HASH)
    assert opener.opened == []


def test_install_falls_back_to_a_mirror_with_an_intact_package(tmp_path: Path) -> None:
    packages = _player_packages()
    bodies = {f'{_LIVE}/{_HASH}-{name}': data for name, data in packages.items()}
    bodies[f'{_LIVE}/{_HASH}-RobloxApp.zip'] = b'corrupted'
    bodies[f'{_AWS}/{_HASH}-RobloxApp.zip'] = packages['RobloxApp.zip']
    version_installer, opener = _installer(tmp_path, packages, bodies=bodies)

    target = version_installer.install(_HASH)

    assert (target / 'RobloxPlayerBeta.exe').read_bytes() == b'player'
    assert f'{_AWS}/{_HASH}-RobloxApp.zip' in opener.opened


def test_install_rejects_packages_that_fail_their_checksum_everywhere(tmp_path: Path) -> None:
    packages = _player_packages()
    bodies = {f'{_LIVE}/{_HASH}-{name}': data for name, data in packages.items()}
    bodies[f'{_LIVE}/{_HASH}-content-sky.zip'] = b'tampered'
    version_installer, _opener = _installer(tmp_path, packages, bodies=bodies)

    with pytest.raises(InstallError, match='checksum mismatch'):
        version_installer.install(_HASH)

    assert list((tmp_path / 'versions').iterdir()) == []


def test_install_refuses_packages_that_escape_the_build(tmp_path: Path) -> None:
    packages = _player_packages()
    packages['content-sky.zip'] = _zip({'..\\..\\..\\escaped.txt': b'evil'})
    version_installer, _opener = _installer(tmp_path, packages)

    with pytest.raises(InstallError, match='unsafe path'):
        version_installer.install(_HASH)

    assert not list(tmp_path.rglob('escaped.txt'))
    assert list((tmp_path / 'versions').iterdir()) == []


@pytest.mark.parametrize(
    'member', ['../x', 'a/../../x', '/etc/passwd', 'C:\\Windows\\x', 'a\\..\\..\\x', '']
)
def test_unsafe_zip_members_are_refused(tmp_path: Path, member: str) -> None:
    assert installer.safe_member_path(tmp_path, 'content', member) is None


def test_safe_zip_members_land_under_their_package_folder(tmp_path: Path) -> None:
    assert installer.safe_member_path(tmp_path, 'content/sky', 'a\\b.tex') == (
        tmp_path / 'content' / 'sky' / 'a' / 'b.tex'
    )
    assert installer.safe_member_path(tmp_path, '', 'RobloxPlayerBeta.exe') == (
        tmp_path / 'RobloxPlayerBeta.exe'
    )


def test_cancelled_installs_leave_nothing_behind(tmp_path: Path) -> None:
    version_installer, _opener = _installer(tmp_path, _player_packages())
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(InstallCancelledError):
        version_installer.install(_HASH, cancel=cancel)

    assert list((tmp_path / 'versions').iterdir()) == []


def test_non_player_builds_are_refused(tmp_path: Path) -> None:
    version_installer, _opener = _installer(tmp_path, {'RobloxStudio.zip': _zip({'a': b'a'})})

    with pytest.raises(InstallError, match='not a Windows Player build'):
        version_installer.install(_HASH)


def test_malformed_hashes_never_touch_the_disk(tmp_path: Path) -> None:
    version_installer, _opener = _installer(tmp_path, _player_packages())

    with pytest.raises(InstallError):
        version_installer.install('..\\version-0123456789abcdef')
    assert not version_installer.is_installed('nonsense')
    assert not (tmp_path / 'versions').exists()


def _fake_build(root: Path, version_hash: str, *, metadata: dict[str, str] | None = None) -> Path:
    directory = root / version_hash
    directory.mkdir(parents=True)
    (directory / 'RobloxPlayerBeta.exe').write_bytes(b'player')
    (directory / 'AppSettings.xml').write_text(APP_SETTINGS_XML, 'utf-8')
    if metadata is not None:
        (directory / METADATA_FILENAME).write_text(json.dumps(metadata), 'utf-8')
    return directory


def test_installed_builds_without_a_recorded_version_are_asked_for_it(tmp_path: Path) -> None:
    recorded = _fake_build(tmp_path / 'Fleasion', _HASH, metadata={'version': '0.2.0.2'})
    other = _fake_build(tmp_path / 'Roblox', _HASH)
    asked: list[Path] = []

    def read_version(exe: Path) -> str:
        asked.append(exe)
        return '0.751.347.7511686'

    found = store.list_installed_versions(
        managed_root=recorded.parent,
        other_roots={VersionSource.ROBLOX: [other.parent]},
        read_version=read_version,
    )

    assert [item.version for item in found] == ['0.2.0.2', '0.751.347.7511686']
    assert asked == [other / 'RobloxPlayerBeta.exe']


@pytest.mark.skipif(sys.platform != 'win32', reason='reads Windows version resources')
def test_file_versions_come_from_the_executables_resources(tmp_path: Path) -> None:
    from fleasion.utils.windows.file_version import read_file_version

    plain = tmp_path / 'plain.exe'
    plain.write_bytes(b'no resources')

    assert read_file_version(Path(os.environ['SYSTEMROOT'], 'System32', 'kernel32.dll'))[0] == '1'
    assert read_file_version(plain) == ''
    assert read_file_version(tmp_path / 'missing.exe') == ''


@pytest.mark.parametrize(
    'version,live,expected',
    [
        ('0.747.0.7471481', '0.751.0.7511594', False),
        ('0.746.0.7461267', '0.751.0.7511594', True),
        ('0.752.0.1', '0.751.0.7511594', False),
        ('0.999.0.1', '1.0.0.1', True),
        ('', '0.751.0.7511594', False),
        ('0.621.0.6210527', '', False),
    ],
)
def test_builds_far_behind_live_are_too_old_to_join(
    version: str, live: str, expected: bool
) -> None:
    assert deployment.is_too_old_to_join(version, live) is expected


def test_fleasions_builds_know_when_they_were_downloaded(tmp_path: Path) -> None:
    recorded = {'version': '0.2.0.2', 'installed_at': '2026-12-18T22:46:49+00:00'}
    _fake_build(tmp_path, _HASH, metadata=recorded)

    (found,) = store.list_installed_versions(managed_root=tmp_path, other_roots={})

    assert found.downloaded_at == datetime.fromisoformat('2026-12-18T22:46:49+00:00')


@pytest.mark.skipif(sys.platform != 'win32', reason='reads Windows file creation times')
@pytest.mark.parametrize('metadata', [None, {'installed_at': 'yesterday'}])
def test_builds_without_a_recorded_download_use_the_players_creation_time(
    tmp_path: Path, metadata: dict[str, str] | None
) -> None:
    before = datetime.now(UTC) - timedelta(minutes=1)
    build = _fake_build(tmp_path, _HASH, metadata=metadata)
    # A launcher may keep the date the build was made as the modified time
    os.utime(build / 'RobloxPlayerBeta.exe', (0, 0))

    (found,) = store.list_installed_versions(managed_root=tmp_path, other_roots={})

    assert found.downloaded_at is not None
    assert before < found.downloaded_at < before + timedelta(minutes=5)


def test_installed_builds_list_fleasions_first_and_each_folder_once(tmp_path: Path) -> None:
    managed = tmp_path / 'Fleasion'
    roblox = tmp_path / 'Roblox'
    _fake_build(managed, 'version-bbbbbbbbbbbbbbbb', metadata={'version': '0.2.0.2'})
    _fake_build(managed, 'version-aaaaaaaaaaaaaaaa')
    _fake_build(roblox, 'version-cccccccccccccccc')
    (roblox / 'version-dddddddddddddddd').mkdir()
    (roblox / 'not-a-version').mkdir()

    found = store.list_installed_versions(
        managed_root=managed,
        other_roots={
            VersionSource.ROBLOX: [roblox],
            VersionSource.OTHER: [roblox, tmp_path / 'gone'],
        },
    )

    assert [(item.version_hash, item.source, item.version) for item in found] == [
        ('version-aaaaaaaaaaaaaaaa', VersionSource.FLEASION, ''),
        ('version-bbbbbbbbbbbbbbbb', VersionSource.FLEASION, '0.2.0.2'),
        ('version-cccccccccccccccc', VersionSource.ROBLOX, ''),
    ]
    assert store.find_installed(found, 'CCCCCCCCCCCCCCCC') == found[2]
    assert store.find_installed(found, 'cccccccccccccccc', managed_only=True) is None
    assert found[0].managed
    assert found[0].player_exe == managed / 'version-aaaaaaaaaaaaaaaa' / 'RobloxPlayerBeta.exe'


@dataclass(frozen=True, slots=True)
class _Pin:
    roblox_version_pin_enabled: bool
    roblox_version_pinned: str


@pytest.mark.skipif(not store.VERSION_MANAGEMENT_SUPPORTED, reason='Windows only')
def test_pinned_player_needs_an_enabled_pin_to_a_complete_fleasion_build(tmp_path: Path) -> None:
    directory = _fake_build(tmp_path, _HASH)
    pinned = _Pin(roblox_version_pin_enabled=True, roblox_version_pinned=_HASH)
    disabled = _Pin(roblox_version_pin_enabled=False, roblox_version_pinned=_HASH)
    empty = _Pin(roblox_version_pin_enabled=True, roblox_version_pinned='')
    missing = _Pin(
        roblox_version_pin_enabled=True, roblox_version_pinned='version-ffffffffffffffff'
    )

    assert store.pinned_player_exe(pinned, root=tmp_path) == directory / 'RobloxPlayerBeta.exe'
    assert store.pinned_player_exe(disabled, root=tmp_path) is None
    assert store.pinned_player_exe(empty, root=tmp_path) is None
    assert store.pinned_player_exe(missing, root=tmp_path) is None
    assert store.pinned_player_exe(None, root=tmp_path) is None

    # A build missing its AppSettings.xml is incomplete and never launched
    (directory / 'AppSettings.xml').unlink()
    assert store.pinned_player_exe(pinned, root=tmp_path) is None


def test_removing_a_build_unregisters_it_from_modifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _fake_build(tmp_path, _HASH)
    other = tmp_path / 'Roblox' / 'version-cccccccccccccccc'
    saved: list[Path] = [other]

    def load() -> list[Path]:
        return list(saved)

    def save(paths: Iterable[Path]) -> None:
        saved[:] = list(paths)

    monkeypatch.setattr(store, 'load_saved_roblox_dirs', load)
    monkeypatch.setattr(store, 'save_saved_roblox_dirs', save)

    store.register_for_modifications(directory)
    assert saved == [other, directory]

    assert store.remove_managed_version(_HASH.upper().replace('VERSION-', ''), root=tmp_path) == (
        directory
    )
    assert saved == [other]
    assert not directory.exists()

    with pytest.raises(ValueError, match='not installed'):
        store.remove_managed_version(_HASH, root=tmp_path)
    with pytest.raises(ValueError, match='Invalid'):
        store.remove_managed_version('../..', root=tmp_path)


def test_removing_a_build_that_is_in_use_leaves_it_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _fake_build(tmp_path, _HASH)
    unregistered: list[Path] = []
    monkeypatch.setattr(store, 'unregister_for_modifications', unregistered.append)

    def refuse(_source: Path, _target: Path) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, 'rename', refuse)

    with pytest.raises(PermissionError):
        store.remove_managed_version(_HASH, root=tmp_path)

    assert store.managed_player_exe(_HASH, root=tmp_path) == directory / 'RobloxPlayerBeta.exe'
    assert unregistered == []


def test_installed_versions_report_their_executable() -> None:
    version = InstalledVersion(_HASH, Path('versions') / _HASH, VersionSource.BLOXSTRAP)
    assert not version.managed
    assert version.player_exe.name == 'RobloxPlayerBeta.exe'
