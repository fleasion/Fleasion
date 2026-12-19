"""Conflict reporting follows effective proxy keys and trayless theme changes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from tests.config_fakes import current_maps
from fleasion.config import app_config as app_config_module
from fleasion.gui import conflicts
from fleasion.proxy.addons.texture_stripper import TextureStripper
from fleasion.proxy.replacement_index import ReplacementIndex
from fleasion.utils.formats.json_types import JsonValue

if TYPE_CHECKING:
    from fleasion.config.types import ReplacementMaps


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> app_config_module.AppConfig:
    monkeypatch.setattr(app_config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(app_config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return app_config_module.load_app_config()


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def _enable(config: app_config_module.AppConfig, name: str, key: str, *, mode: str = 'id') -> None:
    assert config.profiles.create(name)
    rule: dict[str, JsonValue] = {'replace_ids': [key], 'mode': mode}
    if mode == 'id':
        rule['with_id'] = 20001
    elif mode == 'local':
        rule['local_path'] = '/tmp/animation.rbxm'
    elif mode == 'cdn':
        rule['cdn_url'] = 'https://example.invalid/animation'
    config.profiles.set_rules(name, [rule])
    config.profiles.set_enabled(name, True)


def _process(
    stripper: TextureStripper,
    entry: dict[str, JsonValue],
    replacements: ReplacementMaps,
    *,
    batch: str,
) -> dict[str, JsonValue]:
    body = json.dumps([entry]).encode()
    assert stripper.replacements.current().maps == replacements
    changed, _ = stripper.process_batch_request(body, {}, batch_id=batch)
    return cast('dict[str, JsonValue]', json.loads(changed)[0])


@pytest.mark.parametrize('mode', ['id', 'cdn', 'local'])
def test_virtual_animation_config_has_no_effective_proxy_route(
    config: app_config_module.AppConfig, mode: str
) -> None:
    _enable(config, 'r6', 'R6Animation', mode=mode)
    _enable(config, 'r15', 'R15Animation', mode=mode)
    assert conflicts.find_conflicts(config.profiles) == []
    replacements = current_maps(config).maps
    assert 'R6Animation' in replacements[{'id': 0, 'cdn': 2, 'local': 3}[mode]]
    stripper = TextureStripper(ReplacementIndex(config.profiles))
    result = _process(
        stripper,
        {'assetId': 1001, 'assetType': 'Animation', 'assetTypeId': 24, 'requestId': 'a'},
        replacements,
        batch=f'anim-{mode}',
    )
    assert result['assetId'] == 1001
    assert not stripper.has_pending()
    assert not stripper.routes.anim_pending


def test_virtual_animation_rig_scopes_are_disjoint_even_if_routing_is_added() -> None:
    r6 = conflicts._request_scope('R6Animation')  # pyright: ignore[reportPrivateUsage]
    r15 = conflicts._request_scope('R15Animation')  # pyright: ignore[reportPrivateUsage]
    nonplayer = conflicts._request_scope('NonPlayerAnimation')  # pyright: ignore[reportPrivateUsage]
    animation = conflicts._request_scope('24')  # pyright: ignore[reportPrivateUsage]
    assert r6 is not None and r15 is not None and nonplayer is not None
    assert animation is not None
    assert not r6.overlaps(r15)
    assert not r6.overlaps(nonplayer)
    assert not r15.overlaps(nonplayer)
    assert all(scope.overlaps(animation) for scope in (r6, r15, nonplayer))


@pytest.mark.parametrize('key', ['TexturePack:00', '01001:0', '1001:00'])
def test_exact_inert_texturepack_keys_are_not_reported_as_conflicts(
    config: app_config_module.AppConfig, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    _enable(config, 'a', key)
    _enable(config, 'b', key)
    assert conflicts.find_conflicts(config.profiles) == []
    assert key in current_maps(config).maps[0]
    stripper = TextureStripper(ReplacementIndex(config.profiles))

    def generated_slot_map(
        data: list[JsonValue], slot_target_ids: set[int] | None = None
    ) -> dict[int, int]:
        assert data
        return {0: 0}

    monkeypatch.setattr(stripper, 'request_slot_map', generated_slot_map)
    result = _process(
        stripper,
        {'assetId': 1001, 'assetType': 'TexturePack', 'assetTypeId': 63, 'requestId': 'a'},
        current_maps(config).maps,
        batch=f'slot-{key}',
    )
    assert result['assetId'] == 1001


def test_canonical_texturepack_key_still_matches_and_reports_exact_conflict(
    config: app_config_module.AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(config, 'a', 'TexturePack:0')
    _enable(config, 'b', 'TexturePack:0')
    (reported,) = conflicts.find_conflicts(config.profiles)
    assert not reported.potential
    assert reported.winner.config == 'b'
    stripper = TextureStripper(ReplacementIndex(config.profiles))

    def generated_slot_map(
        data: list[JsonValue], slot_target_ids: set[int] | None = None
    ) -> dict[int, int]:
        assert data
        return {0: 0}

    monkeypatch.setattr(stripper, 'request_slot_map', generated_slot_map)
    result = _process(
        stripper,
        {'assetId': 1001, 'assetType': 'TexturePack', 'assetTypeId': 63, 'requestId': 'a'},
        current_maps(config).maps,
        batch='canonical-slot',
    )
    assert result['assetId'] == 20001
