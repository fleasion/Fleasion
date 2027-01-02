from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from fleasion.config import app_config, profiles as profiles_module
from fleasion.config.folder_watcher import ConfigFolderWatcher
from fleasion.config.migrations import SETTINGS_VERSION, VERSION_KEY
from fleasion.config.profiles import DEFAULT_CONFIG, ConfigProfiles
from fleasion.config.settings import Settings
from fleasion.config.settings_file import SettingsFile
from fleasion.proxy.addons.texture_stripper.stripper import TextureStripper
from fleasion.proxy.replacement_index import ReplacementIndex
from fleasion.utils import trash
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from pathlib import Path

    from PySide6.QtWidgets import QApplication


def _profiles(tmp_path: Path, *names: str, **settings: object) -> ConfigProfiles:
    folder = tmp_path / 'configs'
    folder.mkdir()
    for name in names:
        (folder / f'{name}.json').write_text('{"replacement_rules": []}', encoding='utf-8')
    return ConfigProfiles(folder, Settings.model_validate(settings))


def _forbid_scans(monkeypatch: pytest.MonkeyPatch) -> None:
    def scan(_folder: Path) -> object:
        pytest.fail('reading which configs are enabled or shown must not scan the folder')

    monkeypatch.setattr(ConfigProfiles, 'scan', staticmethod(scan))


class _Watcher(ConfigFolderWatcher):
    def scan(self) -> None:
        self._scan()

    def settle(self) -> None:
        """Run the delayed check now, instead of a second after the last change."""
        assert self._retry_timer.isActive()
        self._retry_pending()


def test_loading_drops_configs_whose_files_are_gone(tmp_path: Path) -> None:
    profiles = _profiles(
        tmp_path, 'a', 'b', enabled_configs=['a', 'gone', 'b'], last_config='gone'
    )

    assert profiles.enabled == ['a', 'b']
    assert profiles.shown == 'a'


def test_an_empty_folder_gets_the_default_config(tmp_path: Path) -> None:
    profiles = _profiles(tmp_path)

    assert profiles.names() == [DEFAULT_CONFIG]
    assert profiles.shown == DEFAULT_CONFIG


def test_reading_enabled_and_shown_configs_never_scans_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = _profiles(tmp_path, 'a', 'b', enabled_configs=['b'], last_config='b')
    (profiles.folder / 'b.json').unlink()
    _forbid_scans(monkeypatch)

    assert profiles.enabled == ['b']
    assert profiles.is_enabled('b')
    assert profiles.shown == 'b'


def test_serving_replacements_never_scans_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = _profiles(tmp_path, 'a', enabled_configs=['a', 'gone'])
    profiles.enabled = ['a', 'gone']
    index = ReplacementIndex(profiles)
    _forbid_scans(monkeypatch)

    snapshot = index.current()
    assert snapshot.enabled_configs == ('a', 'gone')
    assert snapshot.maps == ({}, set(), {}, {})


def test_deleting_and_renaming_keep_settings_in_step(tmp_path: Path) -> None:
    profiles = _profiles(tmp_path, 'a', 'b', 'c', enabled_configs=['a', 'b'], last_config='b')

    assert profiles.rename('b', 'renamed')
    assert profiles.enabled == ['a', 'renamed']
    assert profiles.shown == 'renamed'

    assert profiles.delete('renamed')
    assert profiles.enabled == ['a']
    assert profiles.shown == 'a'


def test_a_deleted_config_goes_to_the_trash(tmp_path: Path, trashed: list[Path]) -> None:
    profiles = _profiles(tmp_path, 'a', 'b')

    assert profiles.delete('b')

    assert [path.name for path in trashed] == ['b.json']
    assert profiles.names() == ['a']


def test_the_last_config_is_not_moved_to_the_trash(tmp_path: Path, trashed: list[Path]) -> None:
    profiles = _profiles(tmp_path, 'a')

    assert not profiles.delete('a')
    assert not profiles.delete('a', permanently=True)

    assert trashed == []
    assert profiles.names() == ['a']


def test_a_config_that_cannot_be_trashed_is_kept_until_erased(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = _profiles(tmp_path, 'a', 'b', enabled_configs=['a', 'b'], last_config='b')

    def refuse(_path: object) -> None:
        raise OSError

    monkeypatch.setattr(trash, 'move_to_trash', refuse)

    assert not profiles.delete('b')
    assert profiles.names() == ['a', 'b']
    assert profiles.enabled == ['a', 'b']
    assert profiles.shown == 'b'

    assert profiles.delete('b', permanently=True)
    assert profiles.names() == ['a']
    assert profiles.enabled == ['a']
    assert profiles.deleted() == []


@pytest.mark.parametrize('enabled', [['a'], ['a', 'b']])
def test_a_restored_config_comes_back_as_it_was(tmp_path: Path, enabled: list[str]) -> None:
    profiles = _profiles(tmp_path, 'a', 'b', enabled_configs=enabled)
    profiles.set_rules('b', [{'name': 'mine', 'replace_ids': [1]}])
    profiles.delete('b')
    assert profiles.enabled == ['a']

    # As a later run of Fleasion finds it in the settings file
    saved = profiles._settings.model_dump(mode='json')  # pyright: ignore[reportPrivateUsage]
    profiles = ConfigProfiles(profiles.folder, Settings.model_validate(saved))
    [deleted] = profiles.deleted()

    assert profiles.restore(deleted) == 'b'
    assert profiles.rules('b') == [{'name': 'mine', 'replace_ids': [1]}]
    assert profiles.enabled == enabled
    assert profiles.deleted() == []


def test_a_restored_config_never_replaces_one_with_its_name(tmp_path: Path) -> None:
    profiles = _profiles(tmp_path, 'a', 'b')
    for _ in range(2):
        profiles.delete('b')
        profiles.create('b')

    assert [profiles.restore(deleted) for deleted in profiles.deleted()] == ['b (2)', 'b (3)']
    assert profiles.names() == ['a', 'b', 'b (2)', 'b (3)']


def test_only_configs_still_in_the_trash_can_be_restored(
    tmp_path: Path, trashed: list[Path]
) -> None:
    profiles = _profiles(tmp_path, 'a', 'b', 'c', 'd')
    for name in ('b', 'c', 'd'):
        profiles.delete(name)

    # One was emptied from the trash, and another file took the place of the other
    trashed[0].unlink()
    trashed[1].write_text('{"replacement_rules": [], "other": true}', encoding='utf-8')

    assert [deleted.name for deleted in profiles.deleted()] == ['d']


def test_a_config_that_cannot_be_restored_stays_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = _profiles(tmp_path, 'a', 'b')
    profiles.delete('b')
    [deleted] = profiles.deleted()

    def refuse(_trashed: object, _destination: object) -> None:
        raise PermissionError

    monkeypatch.setattr(trash, 'restore', refuse)
    with pytest.raises(PermissionError):
        profiles.restore(deleted)

    assert profiles.deleted() == [deleted]
    assert profiles.names() == ['a']


@pytest.mark.parametrize(
    ('trashed_as', 'info'),
    [
        ('$Recycle.Bin/S-1-5/$RABC.json', '$Recycle.Bin/S-1-5/$IABC.json'),
        ('Trash/files/b.json', 'Trash/info/b.json.trashinfo'),
    ],
)
def test_restoring_a_file_leaves_no_broken_entry_in_the_trash(
    tmp_path: Path, trashed_as: str, info: str
) -> None:
    for name in (trashed_as, info):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name, encoding='utf-8')
    destination = tmp_path / 'b.json'

    trash.restore(tmp_path / trashed_as, destination)

    assert destination.read_text(encoding='utf-8') == trashed_as
    assert not (tmp_path / trashed_as).exists()
    assert not (tmp_path / info).exists()


def test_restoring_a_file_never_overwrites_another(tmp_path: Path) -> None:
    trashed, destination = tmp_path / 'trashed.json', tmp_path / 'b.json'
    trashed.write_text('old', encoding='utf-8')
    destination.write_text('new', encoding='utf-8')

    with pytest.raises(FileExistsError):
        trash.restore(trashed, destination)

    assert trashed.exists()
    assert destination.read_text(encoding='utf-8') == 'new'


@pytest.mark.usefixtures('qapp')
def test_watcher_forgets_configs_deleted_outside_fleasion(tmp_path: Path) -> None:
    profiles = _profiles(tmp_path, 'a', 'b', enabled_configs=['a', 'b'], last_config='b')
    watcher = _Watcher(profiles)
    changes: list[bool] = []
    watcher.configs_changed.connect(lambda: changes.append(True))
    try:
        (profiles.folder / 'b.json').unlink()
        watcher.scan()
        watcher.settle()
    finally:
        watcher.stop()

    assert profiles.enabled == ['a']
    assert profiles.shown == 'a'
    assert changes == [True]


@pytest.mark.usefixtures('qapp')
def test_watcher_ignores_removed_files_that_are_not_configs(tmp_path: Path) -> None:
    profiles = _profiles(tmp_path, 'a', enabled_configs=['a'])
    (profiles.folder / 'notes.txt').write_text('', encoding='utf-8')
    watcher = _Watcher(profiles)
    changes: list[bool] = []
    watcher.configs_changed.connect(lambda: changes.append(True))
    try:
        (profiles.folder / 'notes.txt').unlink()
        watcher.scan()
    finally:
        watcher.stop()

    assert changes == []


def _run_events(app: QApplication, rounds: int = 5) -> None:
    for _ in range(rounds):
        app.processEvents()


def test_a_build_invalidated_while_compiling_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = _profiles(tmp_path, 'a', enabled_configs=['a'])
    real_compile = profiles_module.compile_rules
    builds: list[int] = []

    def compile_during_invalidation(*args: object) -> object:
        builds.append(len(builds))
        if len(builds) == 1:
            # The folder watcher reports an asset moving while the maps are built
            profiles.invalidate_replacements()
        return real_compile(*args)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(profiles_module, 'compile_rules', compile_during_invalidation)
    profiles.compiled(('a',))
    profiles.compiled(('a',))
    profiles.compiled(('a',))

    # The first build was outdated before it finished, so the second one is kept
    assert builds == [0, 1]


def test_serving_cdn_routes_never_reads_config_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = _profiles(tmp_path, 'a', enabled_configs=['a'])
    stripper = TextureStripper(ReplacementIndex(profiles))
    stats: list[Path] = []
    real_signature = ConfigProfiles.file_signature

    def counting_signature(path: Path) -> object:
        stats.append(path)
        return real_signature(path)

    monkeypatch.setattr(profiles, 'file_signature', counting_signature)
    stripper.has_cdn_route('tr.rbxcdn.com', '/abc')
    stripper.has_pending()
    assert stats == []

    # A rebuild the profiles announce is still noticed
    profiles.invalidate_replacements()
    stripper.has_pending()
    assert stats


def test_watcher_fallback_notices_deleted_configs(qapp: QApplication, tmp_path: Path) -> None:
    profiles = _profiles(tmp_path, 'a', 'b', enabled_configs=['a', 'b'], last_config='b')
    watcher = _Watcher(profiles)
    # The OS can't watch the folder, so only polling sees the deletion
    filesystem = watcher._filesystem_watcher  # pyright: ignore[reportPrivateUsage]
    filesystem.removePaths(filesystem.directories())
    watcher._sync_watched_directories = lambda: None  # type: ignore[method-assign]
    try:
        (profiles.folder / 'b.json').unlink()
        watcher._retry_incomplete_watches()  # pyright: ignore[reportPrivateUsage]
        _run_events(qapp)
        watcher.settle()
    finally:
        watcher.stop()

    assert profiles.enabled == ['a']
    assert profiles.shown == 'a'


def test_deleting_a_config_through_the_watcher_is_saved(qapp: QApplication) -> None:
    config = config_with(enabled_configs=['Default', 'b'], last_config='b')
    config.profiles.create('b')
    config.profiles.enabled = ['Default', 'b']
    config.profiles.show('b')
    watcher = _Watcher(config.profiles)
    try:
        (config.profiles.folder / 'b.json').unlink()
        watcher._on_directory_changed(str(config.profiles.folder))  # pyright: ignore[reportPrivateUsage]
        _run_events(qapp)
        watcher.settle()
    finally:
        watcher.stop()
    config.file.flush()

    reloaded = SettingsFile(config.file.path).settings
    assert reloaded.enabled_configs == ['Default']
    assert reloaded.last_config == 'Default'


def test_legacy_configs_that_fail_to_export_are_kept_and_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_path = tmp_path / 'settings.json'
    folder = tmp_path / 'configs'
    settings_path.write_text(
        json.dumps({'configs': {'Kept': {'replacement_rules': []}}, 'active_config': 'Kept'}),
        encoding='utf-8',
    )
    real_write = profiles_module.write_json

    def failing_write(path: Path, data: object) -> None:
        if path.name == 'Kept.json':
            msg = 'disk full'
            raise OSError(msg)
        real_write(path, data)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(profiles_module, 'write_json', failing_write)
    app_config.AppConfig.load(settings_path, folder).file.flush()
    saved = json.loads(settings_path.read_text())
    assert saved[app_config.UNWRITTEN_CONFIGS_KEY] == {'Kept': {'replacement_rules': []}}
    assert not (folder / 'Kept.json').exists()

    # The next launch, with the disk working again, writes it out
    monkeypatch.setattr(profiles_module, 'write_json', real_write)
    config = app_config.AppConfig.load(settings_path, folder)
    config.file.flush()
    assert (folder / 'Kept.json').exists()
    assert app_config.UNWRITTEN_CONFIGS_KEY not in json.loads(settings_path.read_text())


def test_a_versioned_file_with_a_configs_key_is_not_treated_as_legacy(tmp_path: Path) -> None:
    settings_path = tmp_path / 'settings.json'
    settings_path.write_text(
        json.dumps({VERSION_KEY: SETTINGS_VERSION + 1, 'configs': 'newer', 'audio_volume': 40}),
        encoding='utf-8',
    )
    config = app_config.AppConfig.load(settings_path, tmp_path / 'configs')
    config.file.flush()

    saved = json.loads(settings_path.read_text())
    assert saved['configs'] == 'newer'
    assert saved['audio_volume'] == 40
    assert saved[VERSION_KEY] == SETTINGS_VERSION + 1
