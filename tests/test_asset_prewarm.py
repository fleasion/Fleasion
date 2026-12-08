"""Rule targets are held back from the per-place prewarm stream."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

import pytest

import fleasion.proxy.addons.texture_stripper as stripper_module
from fleasion.proxy.addons.texture_stripper import TextureStripper
from fleasion.proxy.asset_delivery import is_asset_prewarm_path
from fleasion.proxy.asset_prewarm import PrewarmAsset, filter_prewarm_stream

if TYPE_CHECKING:
    from fleasion.config.manager import ConfigManager
    from fleasion.config.types import ReplacementMaps

_PLACE = 292439477


def _event(name: str, data: dict[str, object]) -> bytes:
    return f'event: {name}\ndata: {json.dumps(data)}\n\n'.encode()


def _asset(asset_id: int, type_id: int, requested: str) -> bytes:
    return _event(
        'asset',
        {
            'assetId': asset_id,
            'assetTypeId': type_id,
            'location': f'https://fts.rbxcdn.com/v2/sc1/{asset_id:032x}?__token__=signed',
            'requestKey': {'id': str(asset_id), 'requestedAssetType': requested},
        },
    )


_BUNDLE = _event('bundle', {'target': {'place': {'placeId': _PLACE}}, 'bundleVersion': 'v'})
_DONE = _event('done', {'complete': True})


def _stream(*assets: bytes) -> bytes:
    return _BUNDLE + b''.join(assets) + _DONE


class _Config:
    replacements_generation = 0

    def __init__(
        self,
        *,
        replacements: dict[int | str, int] | None = None,
        removals: set[int | str] | None = None,
        filtered: dict[int | str, tuple[object, ...]] | None = None,
    ) -> None:
        self.replacements: dict[int | str, int] = replacements or {}
        self.removals: set[int | str] = removals or set()
        self.filtered: dict[int | str, tuple[object, ...]] = filtered or {}

    def get_all_replacements(self) -> ReplacementMaps:
        return self.replacements, self.removals, {}, {}

    def get_filtered_replacements(self) -> dict[int | str, tuple[object, ...]]:
        return self.filtered


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def log(self, category: str, message: str) -> None:
        self.lines.append(f'[{category}] {message}')


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> _Log:
    recorder = _Log()
    monkeypatch.setattr(stripper_module, 'log_buffer', recorder)
    return recorder


def _filter(config: _Config, body: bytes) -> bytes | None:
    stripper = TextureStripper(cast('ConfigManager', config))
    return stripper.filter_prewarm(body, config.get_all_replacements())


def test_prewarm_path_is_recognised() -> None:
    assert is_asset_prewarm_path('/v3/assets/prewarm')
    assert is_asset_prewarm_path('/v3/assets/prewarm/?x=1')
    assert not is_asset_prewarm_path('/v3/assets/batch')


def test_matching_events_are_dropped_and_everything_else_kept_byte_for_byte() -> None:
    kept, dropped = _asset(1001, 3, 'Audio'), _asset(1002, 4, 'Mesh')
    trailing = b': keep-alive comment\n\n'
    body = _stream(kept, dropped) + trailing

    result = filter_prewarm_stream(body, lambda asset: asset.asset_id == 1002)
    assert result is not None
    assert result.body == _BUNDLE + kept + _DONE + trailing
    assert result.place_id == _PLACE
    assert result.asset_count == 2
    assert result.held_back == (1002,)


def test_crlf_streams_and_unknown_events_are_handled() -> None:
    body = _stream(_asset(1001, 3, 'Audio'), _event('future', {'x': 1})).replace(b'\n', b'\r\n')
    result = filter_prewarm_stream(body, lambda _asset: True)
    assert result is not None
    assert result.held_back == (1001,)
    assert b'event: future' in result.body
    assert b'1001' not in result.body


def test_bodies_that_are_not_prewarm_streams_are_left_alone() -> None:
    assert filter_prewarm_stream(b'{"assets": []}', lambda _asset: True) is None
    broken = b'event: asset\ndata: {not json\n\n'
    assert filter_prewarm_stream(broken, lambda _asset: True) is None


def test_matcher_sees_asset_type_and_requested_type() -> None:
    seen: list[PrewarmAsset] = []

    def record(asset: PrewarmAsset) -> bool:
        seen.append(asset)
        return False

    filter_prewarm_stream(_stream(_asset(1001, 63, 'TexturePack')), record)
    assert seen == [PrewarmAsset(1001, 63, 'TexturePack')]


@pytest.mark.parametrize(
    ('config', 'held'),
    [
        (_Config(removals={1001}), 1001),
        (_Config(replacements={1002: 9}), 1002),
        # A TexturePack slot rule holds back its whole pack
        (_Config(removals={'1003:1'}), 1003),
        (_Config(removals={'TexturePack:2'}), 1003),
        # Type rules, by type ID or by name
        (_Config(removals={4}), 1002),
        (_Config(removals={'Audio'}), 1001),
        # Filtered rules need the batch path too
        (_Config(filtered={1001: (object(),)}), 1001),
    ],
)
def test_assets_with_any_kind_of_rule_are_held_back(config: _Config, held: int) -> None:
    body = _stream(_asset(1001, 3, 'Audio'), _asset(1002, 4, 'Mesh'), _asset(1003, 63, 'TexturePack'))
    filtered = _filter(config, body)
    assert filtered is not None
    assert f'"assetId": {held},'.encode() not in filtered
    assert filtered.count(b'event: asset') == 2


def test_animation_rules_hold_back_animations() -> None:
    body = _stream(_asset(1004, 24, 'Animation'), _asset(1001, 3, 'Audio'))
    filtered = _filter(_Config(removals={'R15Animation'}), body)
    assert filtered is not None
    assert b'1004' not in filtered
    assert b'1001' in filtered


def test_prewarm_without_rule_targets_is_forwarded_unchanged(log: _Log) -> None:
    body = _stream(_asset(1001, 3, 'Audio'))
    assert _filter(_Config(removals={999999999}), body) is None
    # Still logged, so a prewarm always shows up in the log
    assert len(log.lines) == 1
