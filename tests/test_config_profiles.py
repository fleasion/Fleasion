from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.config import profiles as profiles_module
from fleasion.config.folder_watcher import ConfigFolderWatcher
from fleasion.config.profiles import DEFAULT_CONFIG, ConfigProfiles
from fleasion.config.settings import Settings
from fleasion.proxy.replacement_index import ReplacementIndex

if TYPE_CHECKING:
    from pathlib import Path


def _profiles(tmp_path: Path, *names: str, **settings: object) -> ConfigProfiles:
    folder = tmp_path / 'configs'
    folder.mkdir()
    for name in names:
        (folder / f'{name}.json').write_text('{"replacement_rules": []}', encoding='utf-8')
    return ConfigProfiles(folder, Settings.model_validate(settings))


def _forbid_scans(monkeypatch: pytest.MonkeyPatch) -> None:
    def scan(_folder: Path) -> object:
        pytest.fail('reading which configs are enabled or shown must not scan the folder')

    monkeypatch.setattr(profiles_module, 'scan_config_files', scan)


class _Watcher(ConfigFolderWatcher):
    def scan(self) -> None:
        self._scan()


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


def test_watcher_forgets_configs_deleted_outside_fleasion(tmp_path: Path) -> None:
    if QApplication.instance() is None:
        QApplication([])
    profiles = _profiles(tmp_path, 'a', 'b', enabled_configs=['a', 'b'], last_config='b')
    watcher = _Watcher(profiles)
    changes: list[bool] = []
    watcher.configs_changed.connect(lambda: changes.append(True))
    try:
        (profiles.folder / 'b.json').unlink()
        watcher.scan()
    finally:
        watcher.stop()

    assert profiles.enabled == ['a']
    assert profiles.shown == 'a'
    assert changes == [True]


def test_watcher_ignores_removed_files_that_are_not_configs(tmp_path: Path) -> None:
    if QApplication.instance() is None:
        QApplication([])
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
