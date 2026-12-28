"""Tests for explicit Roblox framerate-cap reset behavior."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from fleasion.modifications import global_settings_manager as gsm_module
from fleasion.modifications.global_settings_manager import GlobalSettingsManager


def _stash_path(stash_dir: Path, roblox_dir: Path) -> Path:
    callback = cast(
        'Callable[[Path, Path], Path]',
        gsm_module.__dict__['_global_settings_stash_path'],
    )
    return callback(stash_dir, roblox_dir)


def _manager(tmp_path: Path, roblox_dir: Path) -> GlobalSettingsManager:
    manager = GlobalSettingsManager.__new__(GlobalSettingsManager)
    manager.__dict__['_stash_dir'] = tmp_path / 'stash'
    manager.__dict__['_user_roblox_dirs'] = [roblox_dir]
    return manager


def _write_settings(path: Path, cap: int) -> None:
    path.write_text(
        (
            '<roblox><Item class="UserGameSettings"><Properties>'
            f'<int name="FramerateCap">{cap}</int>'
            '<bool name="Fullscreen">false</bool>'
            '</Properties></Item></roblox>'
        ),
        encoding='utf-8',
    )


def _stash_dir(manager: GlobalSettingsManager) -> Path:
    return cast('Path', manager.__dict__['_stash_dir'])


def _read_cap(manager: GlobalSettingsManager, path: Path) -> int | None:
    callback = cast('Callable[[Path], int | None]', getattr(manager, '_read_framerate_cap'))
    return callback(path)


def test_reset_framerate_cap_restores_stashed_original(tmp_path: Path) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_settings(settings, 55)

    manager = _manager(tmp_path, roblox_dir)
    stash = _stash_path(_stash_dir(manager), roblox_dir)
    stash.parent.mkdir(parents=True)
    _write_settings(stash, 60)

    manager.reset_framerate_cap()

    assert _read_cap(manager, settings) == 60
    assert not stash.exists()


def test_reset_framerate_cap_replaces_unstashed_legacy_override_with_default(
    tmp_path: Path,
) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_settings(settings, 55)

    manager = _manager(tmp_path, roblox_dir)

    manager.reset_framerate_cap()

    assert _read_cap(manager, settings) == 60
    assert 'Fullscreen' in settings.read_text(encoding='utf-8')


def test_read_framerate_cap_reports_the_active_persisted_value(tmp_path: Path) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    _write_settings(roblox_dir / 'GlobalBasicSettings_13.xml', 55)

    assert _manager(tmp_path, roblox_dir).read_framerate_cap() == 55


def _write_full_settings(path: Path, cap: int, *, fullscreen: str = 'false') -> None:
    path.write_text(
        (
            '<roblox><Item class="UserGameSettings"><Properties>'
            f'<int name="FramerateCap">{cap}</int>'
            f'<bool name="Fullscreen">{fullscreen}</bool>'
            '</Properties></Item></roblox>'
        ),
        encoding='utf-8',
    )


def test_restore_puts_back_only_the_cap_and_keeps_other_in_game_changes(tmp_path: Path) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_full_settings(settings, 144)
    manager = _manager(tmp_path, roblox_dir)

    manager.write(240)
    # The user changes another setting in Roblox while Fleasion's cap is active
    _write_full_settings(settings, 240, fullscreen='true')
    manager.restore()

    assert _read_cap(manager, settings) == 144
    assert '<bool name="Fullscreen">true</bool>' in settings.read_text(encoding='utf-8')
    assert not _stash_path(_stash_dir(manager), roblox_dir).exists()


def test_restore_keeps_a_cap_the_user_chose_in_roblox(tmp_path: Path) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_full_settings(settings, 60)
    manager = _manager(tmp_path, roblox_dir)

    manager.write(120)
    _write_full_settings(settings, 240)  # Raised in Roblox's own settings
    manager.restore()

    assert _read_cap(manager, settings) == 240


def test_restore_never_makes_the_settings_file_read_only(tmp_path: Path) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_full_settings(settings, 60)
    manager = _manager(tmp_path, roblox_dir)
    stash = _stash_path(_stash_dir(manager), roblox_dir)
    stash.parent.mkdir(parents=True)
    _write_full_settings(stash, 60)
    set_read_only = cast('Callable[..., None]', getattr(manager, '_set_read_only'))
    get_read_only_state = cast('Callable[[Path], bool]', getattr(manager, '_get_read_only_state'))
    set_read_only(stash, read_only=True)  # A stash from an older Fleasion

    manager.restore()

    assert not get_read_only_state(settings)


def test_restore_keeps_a_cap_if_the_stash_predates_ownership_metadata(tmp_path: Path) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_full_settings(settings, 180)
    manager = _manager(tmp_path, roblox_dir)
    stash = _stash_path(_stash_dir(manager), roblox_dir)
    stash.parent.mkdir(parents=True)
    _write_full_settings(stash, 60)

    manager.restore()

    assert _read_cap(manager, settings) == 180
    assert not stash.exists()


def test_failed_write_does_not_claim_ownership_of_roblox_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_full_settings(settings, 60)
    manager = _manager(tmp_path, roblox_dir)

    def fail_write(_path: Path, _cap: int) -> bool:
        return False

    monkeypatch.setattr(manager, '_write_framerate_cap', fail_write)
    manager.write(240)
    # The user independently selects this value in Roblox
    _write_full_settings(settings, 240)
    manager.restore()

    assert _read_cap(manager, settings) == 240
    stash = _stash_path(_stash_dir(manager), roblox_dir)
    assert not stash.exists()
    assert not stash.with_name(f'{stash.name}.fleasion-cap').exists()


def test_failed_restore_retains_stash_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    _write_full_settings(settings, 60)
    manager = _manager(tmp_path, roblox_dir)
    manager.write(240)
    stash = _stash_path(_stash_dir(manager), roblox_dir)
    sidecar = stash.with_name(f'{stash.name}.fleasion-cap')

    def fail_write(_path: Path, _cap: int) -> bool:
        return False

    with monkeypatch.context() as patch:
        patch.setattr(manager, '_write_framerate_cap', fail_write)
        manager.restore()

    assert _read_cap(manager, settings) == 240
    assert stash.exists() and sidecar.exists()
    manager.restore()
    assert _read_cap(manager, settings) == 60
    assert not stash.exists() and not sidecar.exists()


def test_write_skips_stashing_malformed_xml(tmp_path: Path) -> None:
    roblox_dir = tmp_path / 'Library' / 'Roblox'
    roblox_dir.mkdir(parents=True)
    settings = roblox_dir / 'GlobalBasicSettings_13.xml'
    corrupt_xml = '<roblox></roblox>\n<junk/>'
    settings.write_text(corrupt_xml, encoding='utf-8')
    manager = _manager(tmp_path, roblox_dir)

    manager.write(240)

    stash = _stash_path(_stash_dir(manager), roblox_dir)
    assert not stash.exists()
    assert not stash.with_name(f'{stash.name}.fleasion-cap').exists()
    assert settings.read_text(encoding='utf-8') == corrupt_xml


def _windows_users(tmp_path: Path) -> list[Path]:
    dirs = [tmp_path / 'Users' / name / 'AppData' / 'Local' / 'Roblox' for name in ('ada', 'bob')]
    for roblox_dir in dirs:
        roblox_dir.mkdir(parents=True)
    return dirs


def test_every_windows_users_cap_is_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    first, second = (path / 'GlobalBasicSettings_13.xml' for path in _windows_users(tmp_path))
    _write_full_settings(first, 60)
    _write_full_settings(second, 144)
    manager = _manager(tmp_path, first.parent)
    manager.__dict__['_user_roblox_dirs'] = [first.parent, second.parent]

    manager.write(240)
    assert (_read_cap(manager, first), _read_cap(manager, second)) == (240, 240)
    manager.restore()

    assert (_read_cap(manager, first), _read_cap(manager, second)) == (60, 144)


def test_shared_windows_backup_from_an_older_version_restores_its_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, 'platform', 'win32')
    without_settings, owner = _windows_users(tmp_path)
    settings = owner / 'GlobalBasicSettings_13.xml'
    _write_full_settings(settings, 240)
    manager = _manager(tmp_path, owner)
    manager.__dict__['_user_roblox_dirs'] = [without_settings, owner]
    legacy = _stash_dir(manager) / 'Local' / 'GlobalBasicSettings_13.xml'
    legacy.parent.mkdir(parents=True)
    _write_full_settings(legacy, 75)
    legacy.with_name(f'{legacy.name}.fleasion-cap').write_text('240', encoding='utf-8')

    manager.restore()

    assert _read_cap(manager, settings) == 75
    assert list(legacy.parent.iterdir()) == []
