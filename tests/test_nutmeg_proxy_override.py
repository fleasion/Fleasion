"""Undoing what Fleasion 2.5.1 wrote to Nutmeg's settings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from fleasion.utils.linux.clients import nutmeg_proxy_override as override
from tests.launcher_fakes import add_old_nutmeg_variables

PROXY_A = 'http://127.0.0.1:58443'


def _read(path: Path) -> dict[str, object]:
    data: object = json.loads(path.read_text(encoding='utf-8'))
    assert isinstance(data, dict)
    return cast('dict[str, object]', data)


def _extra(path: Path) -> dict[str, str]:
    value = _read(path).get('extra_env')
    assert isinstance(value, dict)
    assert all(
        isinstance(k, str) and isinstance(v, str)
        for k, v in cast('dict[object, object]', value).items()
    )
    return cast('dict[str, str]', value)


def test_clear_restores_the_original(tmp_path: Path) -> None:
    config = tmp_path / 'nutmeg/config.json'
    state = tmp_path / 'fleasion/state.json'
    config.parent.mkdir()
    original = {
        'rosemary_path': '/custom/rosemary',
        'extra_env': {
            'CUSTOM': 'untouched',
            'HTTP_PROXY': 'http://previous.example:8080',
            'ROSEMARY_ENVIRON': 'CUSTOM\nLANG',
        },
    }
    config.write_text(json.dumps(original), encoding='utf-8')
    add_old_nutmeg_variables(PROXY_A, config, state)
    assert _extra(config)['HTTP_PROXY'] == PROXY_A

    assert override.clear(config, state)
    assert _read(config) == original
    assert not state.exists()


def test_crash_recovery_preserves_unrelated_user_edits(tmp_path: Path) -> None:
    config = tmp_path / 'config.json'
    state = tmp_path / 'override.json'
    config.write_text('{"extra_env":{"CUSTOM":"original","ALL_PROXY":"old"}}')
    add_old_nutmeg_variables(PROXY_A, config, state)
    updated = _read(config)
    values = _extra(config)
    values['CUSTOM'] = 'user-edited'
    values['HTTPS_PROXY'] = 'http://user-custom-proxy:1234'
    updated['extra_env'] = values
    updated['decorations'] = 'client'
    config.write_text(json.dumps(updated))

    assert override.clear(config, state)
    recovered = _read(config)
    result = _extra(config)
    assert result['CUSTOM'] == 'user-edited'
    assert result['HTTPS_PROXY'] == 'http://user-custom-proxy:1234'
    assert result['ALL_PROXY'] == 'old'
    assert 'HTTP_PROXY' not in result
    assert 'ROSEMARY_ENVIRON' not in result
    assert recovered['decorations'] == 'client'
    assert not state.exists()


def test_settings_that_were_only_made_for_the_proxy_are_removed(tmp_path: Path) -> None:
    config = tmp_path / 'nutmeg/config.json'
    state = tmp_path / 'state.json'
    add_old_nutmeg_variables(PROXY_A, config, state)
    assert _extra(config)['https_proxy'] == PROXY_A
    assert override.clear(config, state)
    assert not config.exists()
    assert not state.exists()


def test_recovery_when_only_the_record_was_written(tmp_path: Path) -> None:
    config = tmp_path / 'config.json'
    state = tmp_path / 'state.json'
    original = '{"extra_env":{"CUSTOM":"preserved"}}'
    config.write_text(original)
    add_old_nutmeg_variables(PROXY_A, config, state)
    config.write_text(original)
    assert override.clear(config, state)
    assert _extra(config) == {'CUSTOM': 'preserved'}
    assert not state.exists()


def test_an_invalid_record_or_a_link_changes_nothing(tmp_path: Path) -> None:
    config = tmp_path / 'config.json'
    state = tmp_path / 'state.json'
    config.write_text('{"extra_env":{}}')
    state.write_text('{"bad":true}')
    assert not override.clear(config, state)
    assert state.exists()

    state.unlink()
    state.symlink_to(config)
    assert not override.clear(config, state)
    assert config.read_text() == '{"extra_env":{}}'


def test_variables_without_a_record_are_removed(tmp_path: Path) -> None:
    config = tmp_path / 'config.json'
    config.write_text('{"extra_env":{"CUSTOM":"mine","ROSEMARY_ENVIRON":"CUSTOM"}}')
    add_old_nutmeg_variables(PROXY_A, config, tmp_path / 'state.json')
    override.remove_unrecorded(config)
    assert _extra(config) == {'CUSTOM': 'mine', 'ROSEMARY_ENVIRON': 'CUSTOM'}


@pytest.mark.parametrize(
    'name, value', [('HTTP_PROXY', 'http://my.proxy:1'), ('NO_PROXY', ''), ('ROSEMARY_ENVIRON', '')]
)
def test_the_users_own_proxy_is_never_taken_for_ours(tmp_path: Path, name: str, value: str) -> None:
    config = tmp_path / 'config.json'
    add_old_nutmeg_variables(PROXY_A, config, tmp_path / 'state.json')
    document = _read(config)
    document['extra_env'] = {**_extra(config), name: value}
    config.write_text(json.dumps(document))
    before = config.read_text()
    override.remove_unrecorded(config)
    assert config.read_text() == before


def test_damaged_settings_do_not_stop_the_cleanup(tmp_path: Path) -> None:
    config = tmp_path / 'config.json'
    override.remove_unrecorded(config)
    config.write_text('{not valid json')
    override.remove_unrecorded(config)
    assert config.read_text() == '{not valid json'
