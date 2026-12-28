"""Config files are user data, so nothing may replace one that Fleasion couldn't read."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, override

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.config import profiles as profiles_module
from fleasion.config.folder_watcher import ConfigFolderWatcher
from fleasion.config.profiles import ConfigProfiles, ConfigUnreadableError
from fleasion.config.settings import Settings

if TYPE_CHECKING:
    from pathlib import Path

    from PySide6.QtCore import QTimer

    from fleasion.utils.formats.json_types import JsonObject, JsonValue

_RULE: JsonObject = {'name': 'Mine', 'replace_ids': ['12345'], 'mode': 'id', 'with_id': 67890}
_TYPO = '{"replacement_rules": [{"name": "Mine", "replace_ids": ["12345"],}]}'


class _CaseInsensitiveProfiles(ConfigProfiles):
    """Finds files the way Windows and macOS do, whatever their case."""

    @override
    def path(self, name: str) -> Path:
        wanted = f'{name}.json'
        found = (
            entry
            for entry in self.folder.iterdir()
            if entry.name.casefold() == wanted.casefold()
        )
        return next(found, self.folder / wanted)


class _Watcher(ConfigFolderWatcher):
    def scan(self) -> None:
        self._scan()

    @property
    def retry_timer(self) -> QTimer:
        return self._retry_timer

    def settle(self) -> None:
        self._retry_pending()


def _list_nothing(_folder: object) -> tuple[list[str], tuple[()]]:
    return [], ()


def _config_file(folder: Path, name: str, *rules: JsonValue) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'{name}.json'
    path.write_text(json.dumps({'replacement_rules': list(rules)}), encoding='utf-8')
    return path


#
# Names that differ only in case
#


@pytest.mark.parametrize('action', ['create', 'duplicate', 'rename'])
def test_a_name_differing_only_in_case_never_overwrites_a_config(
    tmp_path: Path, action: str
) -> None:
    mine = _config_file(tmp_path, 'Mypack', _RULE)
    _config_file(tmp_path, 'Other')
    before = mine.read_bytes()
    profiles = _CaseInsensitiveProfiles(tmp_path, Settings())

    match action:
        case 'create':
            done = profiles.create('mypack')
        case 'duplicate':
            done = profiles.duplicate('Other', 'mypack')
        case _:
            done = profiles.rename('Other', 'mypack')

    assert not done
    assert mine.read_bytes() == before
    assert (tmp_path / 'Other.json').exists()


def test_a_config_can_still_be_renamed_to_another_case(tmp_path: Path) -> None:
    _config_file(tmp_path, 'Mypack', _RULE)

    assert _CaseInsensitiveProfiles(tmp_path, Settings()).rename('Mypack', 'mypack')


#
# Files that can't be read
#


@pytest.mark.parametrize(
    'stored',
    ['{"replacement_rules": {"name": "Mine"}}', '"Mine"', '42'],
)
def test_valid_json_that_is_not_a_config_is_never_overwritten(tmp_path: Path, stored: str) -> None:
    path = tmp_path / 'Mine.json'
    path.write_text(stored, encoding='utf-8')
    profiles = ConfigProfiles(tmp_path, Settings())

    assert profiles.rules('Mine') == []
    with pytest.raises(ConfigUnreadableError):
        profiles.set_rules('Mine', [_RULE])

    assert path.read_text(encoding='utf-8') == stored


def test_a_config_with_a_typo_is_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / 'Mine.json'
    path.write_text(_TYPO, encoding='utf-8')
    profiles = ConfigProfiles(tmp_path, Settings())

    assert profiles.rules('Mine') == []
    with pytest.raises(ConfigUnreadableError):
        profiles.set_rules('Mine', [_RULE])
    with pytest.raises(ConfigUnreadableError):
        profiles.duplicate('Mine', 'Copy')

    assert path.read_text(encoding='utf-8') == _TYPO
    assert not (tmp_path / 'Copy.json').exists()

    # Fixing the typo makes it editable again
    _config_file(tmp_path, 'Mine', _RULE)
    assert profiles.rules('Mine') == [_RULE]
    profiles.set_rules('Mine', [_RULE, _RULE])
    assert json.loads(path.read_text(encoding='utf-8'))['replacement_rules'] == [_RULE, _RULE]


def test_a_config_that_could_not_be_opened_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _config_file(tmp_path, 'Mine', _RULE)
    before = path.read_bytes()
    profiles = ConfigProfiles(tmp_path, Settings())
    real_load = profiles_module.load_json_file

    def locked(_path: Path) -> JsonValue:
        msg = 'The process cannot access the file because it is being used by another process'
        raise PermissionError(msg)

    monkeypatch.setattr(profiles_module, 'load_json_file', locked)
    assert profiles.rules('Mine') == []
    with pytest.raises(ConfigUnreadableError):
        profiles.set_rules('Mine', [])
    assert path.read_bytes() == before

    # Nothing changed on disk, so the failed read must not be remembered
    monkeypatch.setattr(profiles_module, 'load_json_file', real_load)
    assert profiles.rules('Mine') == [_RULE]


def test_an_unlistable_folder_keeps_its_configs_and_which_are_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _config_file(tmp_path, 'Default', _RULE)
    before = path.read_bytes()
    profiles = ConfigProfiles(tmp_path, Settings(enabled_configs=['Default']))

    # A folder that can't be listed looks empty rather than raising
    monkeypatch.setattr(ConfigProfiles, 'scan', staticmethod(_list_nothing))
    profiles.reconcile()

    assert path.read_bytes() == before
    assert profiles.enabled == ['Default']


#
# Editors that delete the file before writing it again
#


def test_a_config_saved_by_deleting_and_recreating_it_stays_enabled(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    path = _config_file(tmp_path, 'Mine', _RULE)
    _config_file(tmp_path, 'Other')
    profiles = ConfigProfiles(
        tmp_path, Settings(enabled_configs=['Mine', 'Other'], last_config='Mine')
    )
    watcher = _Watcher(profiles)
    try:
        path.unlink()
        watcher.scan()
        _config_file(tmp_path, 'Mine', _RULE, _RULE)
        watcher.scan()
        watcher.settle()
    finally:
        watcher.stop()

    assert app is not None
    assert profiles.enabled == ['Mine', 'Other']
    assert profiles.shown == 'Mine'
    assert profiles.rules('Mine') == [_RULE, _RULE]


def test_a_config_deleted_during_another_check_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    path = _config_file(tmp_path, 'Mine', _RULE)
    _config_file(tmp_path, 'Other')
    profiles = ConfigProfiles(
        tmp_path, Settings(enabled_configs=['Mine', 'Other'], last_config='Mine')
    )
    watcher = _Watcher(profiles)
    delays: list[int] = []
    monkeypatch.setattr(watcher.retry_timer, 'start', delays.append)
    try:
        path.unlink()
        watcher.settle()
        assert profiles.enabled == ['Mine', 'Other']

        # No other change in the folder may come to look at it again
        assert len(delays) == 1
        watcher.settle()
        assert profiles.enabled == ['Other']
        assert len(delays) == 1
    finally:
        watcher.stop()
    assert app is not None


#
# Rules with odd IDs
#


@pytest.mark.parametrize('bad', ['1²', '²', '²:5', '205:²', 'TexturePack:²', '9' * 5000])
def test_one_odd_id_never_stops_the_other_configs(tmp_path: Path, bad: str) -> None:
    _config_file(tmp_path, 'Bad', {**_RULE, 'replace_ids': [bad]}, {**_RULE, 'with_id': bad})
    _config_file(tmp_path, 'Good', _RULE)
    profiles = ConfigProfiles(tmp_path, Settings())

    (replacements, removals, _cdn, _local), _filtered = profiles.compiled(('Bad', 'Good'))

    assert replacements == {12345: 67890}
    assert removals == set()
