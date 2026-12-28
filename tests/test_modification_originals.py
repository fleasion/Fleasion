"""The user's own files survive applying, re-applying and restoring modifications."""

from __future__ import annotations

import errno
import json
import plistlib
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.modifications import manager as modifications_manager
from fleasion.modifications.fflag_manager import FastFlagManager
from fleasion.modifications.font_utils import (
    CUSTOM_FONT_REL,
    FAMILIES_REL,
    GENERATED_FAMILIES_MARKER_REL,
    GENERATED_FONT_MARKER_REL,
    apply_custom_font,
    restore_font_families,
)
from fleasion.modifications.global_settings_manager import GlobalSettingsManager
from fleasion.modifications.manager import ModificationManager
from fleasion.modifications.stash_paths import resource_stash_dir

if TYPE_CHECKING:
    from collections.abc import Callable

    type ManagerFactory = Callable[..., ModificationManager]

_FLAGS_REL = Path('ClientSettings') / 'ClientAppSettings.json'
_TARGET = 'content/textures/cursor.png'
_USER_FLAGS = b'{"FIntUserFlag": "1"}'
_FONT = b'\x00\x01\x00\x00fleasion'
_NEW_TARGET = 'content/sounds/new.ogg'
_MANIFEST_REL = FAMILIES_REL / 'Arial.json'
_MANIFEST = b'{"name": "Arial", "faces": [{"name": "Bold", "assetId": "rbxasset://fonts/a.ttf"}]}'


@pytest.fixture
def make_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ManagerFactory:
    """Build real managers over temporary installs, saved data and originals."""
    config = tmp_path / 'config'
    config.mkdir()
    monkeypatch.setattr(modifications_manager, 'MODIFICATIONS_JSON', config / 'modifications.json')
    monkeypatch.setattr(modifications_manager, 'MOD_ORIGINALS_DIR', config / 'ModOriginals')
    monkeypatch.setattr(modifications_manager, 'MOD_CACHE_DIR', config / 'ModCache')
    monkeypatch.setattr(modifications_manager, 'READ_ONLY_STATE_FILE', config / 'modes.json')
    no_dirs: list[Path] = []
    monkeypatch.setattr(
        GlobalSettingsManager, '_find_all_user_roblox_dirs', staticmethod(lambda: no_dirs)
    )

    def build(
        *installs: Path,
        entries: list[dict[str, object]] | None = None,
        flags: dict[str, object] | None = None,
    ) -> ModificationManager:
        if entries is not None or flags is not None:
            data = {
                'entries': entries or [],
                'fast_flags_enabled': flags is not None,
                'fast_flags': flags or {},
                'global_settings': {},
            }
            (config / 'modifications.json').write_text(json.dumps(data), encoding='utf-8')
        monkeypatch.setattr(modifications_manager, '_find_roblox_dirs', lambda: list(installs))
        return ModificationManager()

    return build


def _entry(source: Path, target: str = _TARGET, **extra: object) -> dict[str, object]:
    return {
        'id': target,
        'display_name': target,
        'target_path': target,
        'source_type': 'local_file',
        'source_value': str(source),
        'status': 'applied',
        **extra,
    }


def _put(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _deny_writes_under(
    monkeypatch: pytest.MonkeyPatch, denied: Path, code: int = errno.EACCES
) -> None:
    write_bytes = Path.write_bytes

    def fake_write_bytes(path: Path, data: bytes) -> int:
        if path.is_relative_to(denied):
            raise OSError(code, 'protected install', str(path))
        return write_bytes(path, data)

    monkeypatch.setattr(Path, 'write_bytes', fake_write_bytes)


def _files(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob('*')
        if path.is_file()
    }


#
# FastFlags
#


def test_restoring_flags_twice_keeps_the_users_settings_file(tmp_path: Path) -> None:
    install = tmp_path / 'install'
    settings = _put(install / _FLAGS_REL, _USER_FLAGS)
    flags = FastFlagManager([install], tmp_path / 'stash')

    flags.write({'grey_sky': True})
    flags.restore()
    flags.restore()

    assert settings.read_bytes() == _USER_FLAGS


def test_restoring_flags_never_written_leaves_the_settings_file(tmp_path: Path) -> None:
    install = tmp_path / 'install'
    settings = _put(install / _FLAGS_REL, _USER_FLAGS)

    FastFlagManager([install], tmp_path / 'stash').restore()

    assert settings.read_bytes() == _USER_FLAGS


def test_flags_written_repeatedly_are_not_saved_as_the_original(tmp_path: Path) -> None:
    install = tmp_path / 'install'
    flags = FastFlagManager([install], tmp_path / 'stash')

    flags.write({'grey_sky': True})
    flags.write({'pause_voxelizer': True})
    flags.restore()

    assert not (install / _FLAGS_REL).exists()

    # A file the user adds afterwards is theirs
    settings = _put(install / _FLAGS_REL, _USER_FLAGS)
    flags.restore()
    assert settings.read_bytes() == _USER_FLAGS


def test_flags_left_by_a_crash_of_an_older_version_are_removed(tmp_path: Path) -> None:
    install = tmp_path / 'install'
    FastFlagManager([install], tmp_path / 'older').write({'grey_sky': True})

    # Older versions kept no record that this file had not existed
    flags = FastFlagManager([install], tmp_path / 'stash')
    flags.write({'grey_sky': True})
    flags.restore()

    assert not (install / _FLAGS_REL).exists()


def test_flags_backed_up_by_an_older_version_still_restore(tmp_path: Path) -> None:
    install = tmp_path / 'install'
    settings = _put(install / _FLAGS_REL, b'{"FFlagDebugSkyGray": "True"}')
    stash = tmp_path / 'stash'
    _put(resource_stash_dir(stash, install) / _FLAGS_REL, _USER_FLAGS)

    FastFlagManager([install], stash).restore()

    assert settings.read_bytes() == _USER_FLAGS


def test_refused_flags_leave_no_stale_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = tmp_path / 'install'
    settings = _put(install / _FLAGS_REL, _USER_FLAGS)
    flags = FastFlagManager([install], tmp_path / 'stash')
    with monkeypatch.context() as patch:
        _deny_writes_under(patch, install)
        assert flags.write({'grey_sky': True}) == {install}

    # The user edits the file Fleasion never changed
    settings.write_bytes(b'{"FIntUserFlag": "2"}')
    flags.restore()

    assert settings.read_bytes() == b'{"FIntUserFlag": "2"}'


#
# Sober
#


@pytest.fixture
def sober(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[list[Path], Path]:
    """Sober's two resource roots, which share one config file."""
    monkeypatch.setattr(sys, 'platform', 'linux')
    root = tmp_path / '.var' / 'app' / 'org.vinegarhq.Sober'
    overlay = root / 'data' / 'sober' / 'asset_overlay'
    legacy = root / 'data' / 'sober' / 'exe'
    config = root / 'config' / 'sober' / 'config.json'
    for path in (overlay, legacy, config.parent):
        path.mkdir(parents=True)
    monkeypatch.setattr('fleasion.utils.linux.desktop.SOBER_ASSET_OVERLAY_DIR', overlay)
    monkeypatch.setattr('fleasion.utils.linux.desktop.SOBER_LEGACY_EXE_DIR', legacy)
    monkeypatch.setattr('fleasion.utils.linux.desktop.SOBER_CONFIG_FILE', config)
    return [overlay, legacy], config


def test_restoring_sober_twice_keeps_its_original_flags(
    tmp_path: Path, sober: tuple[list[Path], Path]
) -> None:
    (overlay, _legacy), config = sober
    original = {'close_on_leave': False, 'fflags': {'FIntUserFlag': 1}}
    config.write_text(json.dumps(original), encoding='utf-8')
    flags = FastFlagManager([overlay], tmp_path / 'stash')

    flags.write({'grey_sky': True})
    flags.restore()
    flags.restore()

    assert json.loads(config.read_bytes()) == original


def test_sober_roots_sharing_a_config_restore_its_original_flags(
    tmp_path: Path, sober: tuple[list[Path], Path]
) -> None:
    roots, config = sober
    original = {'fflags': {'FIntUserFlag': 1}}
    config.write_text(json.dumps(original), encoding='utf-8')
    flags = FastFlagManager(roots, tmp_path / 'stash')

    flags.write({'grey_sky': True})
    flags.write({'grey_sky': True})
    flags.restore()

    assert json.loads(config.read_bytes()) == original


def test_older_backups_of_both_sober_roots_restore_the_original(
    tmp_path: Path, sober: tuple[list[Path], Path]
) -> None:
    roots, config = sober
    stash = tmp_path / 'stash'
    original = b'{"close_on_leave": false}'
    ours = b'{"close_on_leave": false, "fflags": {"FFlagDebugSkyGray": true}}'
    config.write_bytes(ours)
    _put(resource_stash_dir(stash, roots[0]) / 'sober_config.json', original)
    _put(resource_stash_dir(stash, roots[1]) / 'sober_config.json', ours)

    FastFlagManager(roots, stash).restore()
    assert config.read_bytes() == original


def test_older_backups_of_both_sober_roots_keep_settings_changed_meanwhile(
    tmp_path: Path, sober: tuple[list[Path], Path]
) -> None:
    roots, config = sober
    stash = tmp_path / 'stash'
    ours = {'close_on_leave': False, 'fflags': {'FFlagDebugSkyGray': True}}
    originals = ({'close_on_leave': False, 'fflags': {'FIntUserFlag': 1}}, ours)
    for root, original in zip(roots, originals, strict=True):
        backup = resource_stash_dir(stash, root) / 'sober_config.json'
        _put(backup, json.dumps(original).encode())
    config.write_text(json.dumps({**ours, 'close_on_leave': True}), encoding='utf-8')

    FastFlagManager(roots, stash).restore()
    assert json.loads(config.read_bytes()) == {
        'close_on_leave': True,
        'fflags': {'FIntUserFlag': 1},
    }


def test_flags_are_removed_from_a_config_sober_created_later(
    tmp_path: Path, sober: tuple[list[Path], Path]
) -> None:
    (overlay, _legacy), config = sober
    flags = FastFlagManager([overlay], tmp_path / 'stash')

    flags.write({'grey_sky': True})
    payload = json.loads(config.read_bytes())
    config.write_text(json.dumps({**payload, 'close_on_leave': True}), encoding='utf-8')
    flags.write({'grey_sky': True})
    flags.restore()

    assert json.loads(config.read_bytes()) == {'close_on_leave': True}


@pytest.mark.parametrize(
    'user_flags', [{'fflags': {'FIntUserFlag': 1}}, {'fflags': {}}, {}], ids=['some', 'empty', 'none']
)
@pytest.mark.parametrize('read_only', [False, True])
def test_restoring_sober_keeps_settings_changed_meanwhile(
    tmp_path: Path,
    sober: tuple[list[Path], Path],
    user_flags: dict[str, object],
    read_only: bool,
) -> None:
    roots, config = sober
    config.write_text(
        json.dumps({'close_on_leave': False, 'removed': 1, **user_flags}), encoding='utf-8'
    )
    flags = FastFlagManager(roots, tmp_path / 'stash')
    flags.write({'grey_sky': True})

    ours = json.loads(config.read_bytes())['fflags']
    config.write_text(
        json.dumps({'close_on_leave': True, 'fflags': ours, 'added': [1]}), encoding='utf-8'
    )
    if read_only:
        config.chmod(0o444)
    flags.restore()

    expected = {'close_on_leave': True, 'added': [1], **user_flags}
    assert json.loads(config.read_bytes()) == expected
    assert bool(config.stat().st_mode & 0o200) is not read_only

    # Restoring again on exit must not undo what the user does after that
    config.chmod(0o644)
    config.write_text('{"fflags": {"FIntUserFlag": 2}}', encoding='utf-8')
    flags.restore()
    assert config.read_text(encoding='utf-8') == '{"fflags": {"FIntUserFlag": 2}}'


@pytest.mark.parametrize('damaged', [None, b'', b'{"fflags": ', b'\xff\xfe\xff', b'[]'])
@pytest.mark.parametrize('written_again', [False, True])
def test_restoring_a_damaged_sober_config_uses_the_whole_backup(
    tmp_path: Path,
    sober: tuple[list[Path], Path],
    damaged: bytes | None,
    written_again: bool,
) -> None:
    roots, config = sober
    original = {'close_on_leave': False, 'fflags': {'FIntUserFlag': 1}}
    config.write_text(json.dumps(original), encoding='utf-8')
    flags = FastFlagManager(roots, tmp_path / 'stash')
    flags.write({'grey_sky': True})

    if damaged is None:
        config.unlink()
    else:
        config.write_bytes(damaged)
    if written_again:
        flags.write({'grey_sky': True})
    flags.restore()

    assert json.loads(config.read_bytes()) == original


def test_an_original_sober_config_that_cannot_be_parsed_comes_back_whole(
    tmp_path: Path, sober: tuple[list[Path], Path]
) -> None:
    roots, config = sober
    original = b'{"close_on_leave": false, // comment\n "fflags": {}}'
    config.write_bytes(original)
    flags = FastFlagManager(roots, tmp_path / 'stash')

    flags.write({'grey_sky': True})
    assert 'fflags' in json.loads(config.read_bytes())
    flags.restore()

    assert config.read_bytes() == original


#
# Modification files
#


def test_reapplied_new_file_is_not_saved_as_the_original(
    tmp_path: Path, make_manager: ManagerFactory
) -> None:
    install = tmp_path / 'install'
    source = _put(tmp_path / 'source.png', b'mod')
    manager = make_manager(install, entries=[_entry(source)])

    manager.reapply_all()
    manager.reapply_all()
    assert (install / _TARGET).read_bytes() == b'mod'
    manager.restore_all()

    assert not (install / _TARGET).exists()


def test_restoring_everything_twice_keeps_the_users_files(
    tmp_path: Path, make_manager: ManagerFactory
) -> None:
    install = tmp_path / 'install'
    target = _put(install / _TARGET, b'original')
    settings = _put(install / _FLAGS_REL, _USER_FLAGS)
    font = _put(install / CUSTOM_FONT_REL, b'user font')
    manager = make_manager(
        install,
        entries=[
            _entry(_put(tmp_path / 'source.png', b'mod')),
            _entry(_put(tmp_path / 'font.ttf', _FONT), CUSTOM_FONT_REL.as_posix(), _is_font=True),
        ],
        flags={'grey_sky': True},
    )

    manager.reapply_all()
    assert (target.read_bytes(), font.read_bytes()) == (b'mod', _FONT)
    manager.restore_all()
    manager.restore_all()

    assert target.read_bytes() == b'original'
    assert settings.read_bytes() == _USER_FLAGS
    assert font.read_bytes() == b'user font'


def test_exit_restores_installs_modded_by_a_partly_failed_entry(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    denied, writable = tmp_path / 'denied', tmp_path / 'writable'
    for install in (denied, writable):
        _put(install / _TARGET, b'original')
    manager = make_manager(
        denied, writable, entries=[_entry(_put(tmp_path / 'source.png', b'mod'))]
    )
    _deny_writes_under(monkeypatch, denied)

    manager.reapply_all()
    assert manager.entries[0].get('status') == 'error'
    assert (writable / _TARGET).read_bytes() == b'mod'
    manager.restore_all()

    assert (writable / _TARGET).read_bytes() == b'original'


def test_one_install_that_cannot_be_restored_does_not_stop_the_others(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    denied, writable = tmp_path / 'denied', tmp_path / 'writable'
    for install in (denied, writable):
        _put(install / _TARGET, b'original')
    manager = make_manager(
        denied, writable, entries=[_entry(_put(tmp_path / 'source.png', b'mod'))]
    )
    manager.reapply_all()
    copy2 = modifications_manager.shutil.copy2

    def fake_copy2(source: Path, destination: Path) -> object:
        if destination.is_relative_to(denied):
            msg = 'protected install'
            raise PermissionError(msg)
        return copy2(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(modifications_manager.shutil, 'copy2', fake_copy2)
        assert not manager.clear_entry(_TARGET)
    assert (writable / _TARGET).read_bytes() == b'original'

    # The backup is kept until it could be used
    assert manager.clear_entry(_TARGET)
    assert (denied / _TARGET).read_bytes() == b'original'


@pytest.mark.parametrize('code', [errno.EACCES, errno.EROFS, errno.ENOSPC])
def test_one_install_that_cannot_be_written_does_not_stop_the_others(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    denied, writable = tmp_path / 'denied', tmp_path / 'writable'
    for install in (denied, writable):
        _put(install / _TARGET, b'original')
        _put(install / _FLAGS_REL, _USER_FLAGS)
    before = _files(writable)
    source = _put(tmp_path / 'source.png', b'mod')
    manager = make_manager(denied, writable, entries=[_entry(source)], flags={'grey_sky': True})

    with monkeypatch.context() as patch:
        _deny_writes_under(patch, denied, code)
        manager.reapply_all()
    refused = [] if code == errno.ENOSPC else [denied]
    assert manager.entries[0].get('status') == 'error'
    assert manager.take_permission_denied_dirs() == refused
    assert (writable / _TARGET).read_bytes() == b'mod'
    assert b'FFlagDebugSkyGray' in (writable / _FLAGS_REL).read_bytes()
    assert _files(denied) == before

    manager.restore_all()
    assert _files(writable) == _files(denied) == before


#
# Modifications left by a crash
#


def _make_client(install: Path) -> dict[str, bytes]:
    """An install with a file of the user's for everything that gets modified."""
    _put(install / _TARGET, b'original')
    _put(install / _FLAGS_REL, _USER_FLAGS)
    _put(install / _MANIFEST_REL, _MANIFEST)
    return _files(install)


def _modify_everything(tmp_path: Path, make_manager: ManagerFactory, install: Path) -> None:
    source = _put(tmp_path / 'source.png', b'mod')
    font = _put(tmp_path / 'font.ttf', _FONT)
    make_manager(
        install,
        entries=[
            _entry(source),
            _entry(source, _NEW_TARGET),
            _entry(font, CUSTOM_FONT_REL.as_posix(), _is_font=True),
        ],
        flags={'grey_sky': True},
    ).reapply_all()


@pytest.mark.parametrize('saved', [b'{"entries": [', None], ids=['damaged', 'missing'])
def test_everything_is_restored_without_the_saved_modifications(
    tmp_path: Path, make_manager: ManagerFactory, saved: bytes | None
) -> None:
    install = tmp_path / 'install'
    before = _make_client(install)
    _modify_everything(tmp_path, make_manager, install)
    assert all((_files(install)[name] != content) for name, content in before.items())

    data = tmp_path / 'config' / 'modifications.json'
    data.unlink()
    if saved is not None:
        data.write_bytes(saved)
    manager = make_manager(install)
    assert manager.entries == []
    manager.restore_all()

    assert _files(install) == before
    assert _files(tmp_path / 'config' / 'ModOriginals') == {}


@pytest.mark.parametrize('with_entries', [False, True])
def test_everything_an_older_version_modified_is_restored(
    tmp_path: Path, make_manager: ManagerFactory, with_entries: bool
) -> None:
    install = tmp_path / 'install'
    before = _make_client(install)
    stash = resource_stash_dir(tmp_path / 'config' / 'ModOriginals', install)
    generated = FAMILIES_REL / 'Generated.json'

    # Older versions listed the manifests they created in one file
    for name, content in before.items():
        _put(stash / name, content)
        _put(install / name, b'modified')
    _put(stash / f'{_NEW_TARGET}.fleasion_new', b'')
    _put(stash / GENERATED_FONT_MARKER_REL, b'')
    _put(stash / GENERATED_FAMILIES_MARKER_REL, b'["Generated.json"]')
    for name in (_NEW_TARGET, CUSTOM_FONT_REL.as_posix(), generated.as_posix()):
        _put(install / name, b'created')

    font = _put(tmp_path / 'font.ttf', _FONT)
    source = _put(tmp_path / 'source.png', b'mod')
    entries = [_entry(source, name) for name in (_TARGET, _NEW_TARGET)]
    entries.append(_entry(font, CUSTOM_FONT_REL.as_posix(), _is_font=True))
    manager = make_manager(
        install,
        entries=entries if with_entries else [],
        flags={'grey_sky': True} if with_entries else None,
    )
    if with_entries:
        manager.reapply_all()
    manager.restore_all()

    assert _files(install) == before
    assert _files(stash) == {}


#
# Custom font
#


def test_a_font_manifest_whose_backup_was_cut_short_stays_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = tmp_path / 'install'
    manifest = _put(install / _MANIFEST_REL, _MANIFEST)

    # The disk is full partway through the copy
    def fail_partway(source: Path, destination: Path) -> None:
        destination.write_bytes(source.read_bytes()[:10])
        raise OSError(errno.ENOSPC, 'No space left on device')

    with monkeypatch.context() as patch:
        patch.setattr(shutil, 'copy2', fail_partway)
        with pytest.raises(OSError, match='No space'):
            apply_custom_font(_FONT, [install], tmp_path / 'stash')
    restore_font_families([install], tmp_path / 'stash')

    assert manifest.read_bytes() == _MANIFEST


def test_a_refused_font_manifest_does_not_fail_the_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = tmp_path / 'install'
    manifest = _put(install / _MANIFEST_REL, _MANIFEST)
    protected = install / FAMILIES_REL
    path_open, copy2 = Path.open, shutil.copy2

    def refuse(path: Path) -> None:
        if path.is_relative_to(protected):
            raise PermissionError

    def fake_open(path: Path, mode: str = 'r', *args: object, **kwargs: object) -> object:
        if 'w' in mode:
            refuse(path)
        return cast('Callable[..., object]', path_open)(path, mode, *args, **kwargs)

    def fake_copy2(source: Path, destination: Path) -> object:
        refuse(destination)
        return copy2(source, destination)

    monkeypatch.setattr(Path, 'open', fake_open)
    monkeypatch.setattr(shutil, 'copy2', fake_copy2)
    with pytest.raises(PermissionError):
        apply_custom_font(_FONT, [install], tmp_path / 'stash')
    restore_font_families([install], tmp_path / 'stash')

    assert _files(install) == {_MANIFEST_REL.as_posix(): _MANIFEST}
    assert manifest.read_bytes() == _MANIFEST


def test_clearing_a_font_that_never_applied_keeps_an_existing_custom_font(tmp_path: Path) -> None:
    install = tmp_path / 'install'
    font = _put(install / CUSTOM_FONT_REL, b'user font')

    restore_font_families([install], tmp_path / 'stash')

    assert font.read_bytes() == b'user font'


def test_restoring_a_font_twice_keeps_an_existing_custom_font(tmp_path: Path) -> None:
    install = tmp_path / 'install'
    font = _put(install / CUSTOM_FONT_REL, b'user font')

    apply_custom_font(_FONT, [install], tmp_path / 'stash')
    restore_font_families([install], tmp_path / 'stash')
    restore_font_families([install], tmp_path / 'stash')

    assert font.read_bytes() == b'user font'


def test_denied_font_is_reported_and_applied_to_the_other_installs(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    denied, writable = tmp_path / 'denied', tmp_path / 'writable'
    for install in (denied, writable):
        install.mkdir()
    source = _put(tmp_path / 'font.ttf', _FONT)
    manager = make_manager(
        denied, writable, entries=[_entry(source, CUSTOM_FONT_REL.as_posix(), _is_font=True)]
    )
    _deny_writes_under(monkeypatch, denied)

    manager.reapply_all()

    assert manager.take_permission_denied_dirs() == [denied.resolve()]
    assert manager.entries[0].get('status') == 'error'
    assert (writable / CUSTOM_FONT_REL).read_bytes() == _FONT


#
# Windows installs with the same version folder
#


def _windows_installs(tmp_path: Path) -> tuple[Path, Path]:
    version = Path('Roblox') / 'Versions' / 'version-0123456789abcdef'
    return tmp_path / 'ProgramFiles' / version, tmp_path / 'LocalAppData' / version


def test_windows_installs_with_the_same_version_folder_restore_separately(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    first, second = _windows_installs(tmp_path)
    for install, data in ((first, b'first'), (second, b'second')):
        _put(install / _TARGET, data)
        _put(install / _FLAGS_REL, data)
    manager = make_manager(
        first,
        second,
        entries=[_entry(_put(tmp_path / 'source.png', b'mod'))],
        flags={'grey_sky': True},
    )

    manager.reapply_all()
    manager.restore_all()

    for install, data in ((first, b'first'), (second, b'second')):
        assert (install / _TARGET).read_bytes() == data
        assert (install / _FLAGS_REL).read_bytes() == data


def test_shared_windows_backup_from_an_older_version_restores_both_installs(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    first, second = _windows_installs(tmp_path)
    for install in (first, second):
        _put(install / _TARGET, b'mod')
        _put(install / _FLAGS_REL, json.dumps({'FFlagDebugSkyGray': 'True'}, indent=2).encode())
    shared = tmp_path / 'config' / 'ModOriginals' / first.name
    _put(shared / _TARGET, b'original')
    _put(shared / _FLAGS_REL, _USER_FLAGS)
    manager = make_manager(
        first,
        second,
        entries=[_entry(_put(tmp_path / 'source.png', b'mod'))],
        flags={'grey_sky': True},
    )

    manager.reapply_all()
    manager.restore_all()

    # Both installs hold the same build, but flags are the first install's own
    assert (first / _TARGET).read_bytes() == b'original'
    assert (second / _TARGET).read_bytes() == b'original'
    assert (first / _FLAGS_REL).read_bytes() == _USER_FLAGS
    assert not (second / _FLAGS_REL).exists()
    assert not shared.exists()


def test_an_install_found_under_two_spellings_gets_the_older_backup_back(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    install, _other = _windows_installs(tmp_path)
    settings = _put(install / _FLAGS_REL, b'{"FFlagDebugSkyGray": "True"}')
    junction = tmp_path / 'Junction'
    junction.symlink_to(install.parent, target_is_directory=True)
    _put(tmp_path / 'config' / 'ModOriginals' / install.name / _FLAGS_REL, _USER_FLAGS)

    make_manager(install, junction / install.name).restore_all()

    assert settings.read_bytes() == _USER_FLAGS


def test_an_older_backup_of_an_install_found_later_is_used(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    install, _other = _windows_installs(tmp_path)
    target = _put(install / _TARGET, b'mod')
    _put(tmp_path / 'config' / 'ModOriginals' / install.name / _TARGET, b'original')
    manager = make_manager()

    monkeypatch.setattr(modifications_manager, '_find_roblox_dirs', lambda: [install])
    manager.refresh_roblox_dirs()
    manager.restore_all()

    assert target.read_bytes() == b'original'


#
# A macOS app that updates itself in place
#


def _set_version(install: Path, version: str) -> None:
    info = {'CFBundleShortVersionString': version, 'CFBundleVersion': version}
    _put(install.parent / 'Info.plist', plistlib.dumps(info))


@pytest.mark.parametrize('reapplied', [False, True])
def test_an_updated_client_keeps_its_new_files(
    tmp_path: Path, make_manager: ManagerFactory, monkeypatch: pytest.MonkeyPatch, reapplied: bool
) -> None:
    monkeypatch.setattr(sys, 'platform', 'darwin')
    install = tmp_path / 'Roblox.app' / 'Contents' / 'Resources'
    _make_client(install)
    _set_version(install, '1')
    _modify_everything(tmp_path, make_manager, install)
    assert (install / _NEW_TARGET).read_bytes() == b'mod'

    # Fleasion ended without restoring, and the update ships a file it had created
    _set_version(install, '2')
    updated = {
        _TARGET: b'updated',
        _NEW_TARGET: b'new in this version',
        _MANIFEST_REL.as_posix(): _MANIFEST.replace(b'Bold', b'Light'),
        CUSTOM_FONT_REL.as_posix(): b'font of this version',
    }
    for name, content in updated.items():
        _put(install / name, content)
    manager = make_manager(install)
    if reapplied:
        manager.reapply_all()
        assert (install / _TARGET).read_bytes() == b'mod'
    manager.restore_all()

    assert _files(install) == {**updated, _FLAGS_REL.as_posix(): _USER_FLAGS}
