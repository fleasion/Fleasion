"""Rule targets are held back from the per-place prewarm stream."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.addons.cache_scraper import CacheScraper
from fleasion.proxy.addons.texture_stripper import TextureStripper
from fleasion.proxy.assets.delivery import is_asset_prewarm_path
from fleasion.proxy.assets.prewarm import (
    PrewarmAsset,
    filter_prewarm_stream,
    prewarm_asset_items,
)
from fleasion.utils.roblox.asset_types import AssetType
from tests.proxy_fakes import replacements_from

if TYPE_CHECKING:
    from fleasion.cache.cache_manager import CacheManager
    from fleasion.config.types import ReplacementMaps

_PLACE = 292439477
_PACK = 88088208586015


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


def _filter(config: _Config, body: bytes) -> bytes | None:
    stripper = TextureStripper(replacements_from(config))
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


def test_prewarm_without_rule_targets_is_forwarded_unchanged(logged: list[str]) -> None:
    body = _stream(_asset(1001, 3, 'Audio'))
    assert _filter(_Config(removals={999999999}), body) is None
    # Reported anyway, so a prewarm always shows up in the log
    assert len(logged) == 1


def test_prewarm_asset_items_extracts_valid_asset_events() -> None:
    body = _stream(
        _asset(1001, 3, 'Audio'),
        _event('asset', {'assetId': 0}),
        _event('other', {'assetId': 9999}),
        b'event: asset\ndata: {not json\n\n',
    ).replace(b'\n', b'\r\n')
    items = prewarm_asset_items(body)
    assert [item['assetId'] for item in items] == [1001]


def _enabled_scraper() -> CacheScraper:
    scraper = CacheScraper(cast('CacheManager', SimpleNamespace()))
    scraper.set_enabled(True)
    return scraper


def test_cache_scraper_registers_prewarm_assets() -> None:
    scraper = _enabled_scraper()
    body = _stream(_asset(1001, 3, 'Audio'), _asset(1002, 4, 'Mesh'))
    scraper.process_prewarm_response(body)

    assert 1001 in scraper.cache_logs
    assert scraper.cache_logs[1001]['assetTypeId'] == 3
    assert 1002 in scraper.cache_logs
    assert scraper.cache_logs[1002]['assetTypeId'] == 4
    url_1001 = scraper.cache_logs[1001]['location'].split('?')[0]
    url_1002 = scraper.cache_logs[1002]['location'].split('?')[0]
    assert url_1001 in scraper._url_to_asset  # pyright: ignore[reportPrivateUsage]
    assert url_1002 in scraper._url_to_asset  # pyright: ignore[reportPrivateUsage]


def _texturepack_asset(index: int, slot: int, quality: int) -> bytes:
    fidelity = base64.b64encode(bytes((slot << 5, quality << 6))).decode()
    representation = {'format': 'ktx2', 'majorVersion': '8', 'fidelity': fidelity}
    encoded = base64.b64encode(json.dumps([representation]).encode()).decode()
    return _event(
        'asset',
        {
            'assetId': _PACK,
            'assetTypeId': AssetType.TexturePack,
            'location': f'https://fts.rbxcdn.com/v2/sc1/{index:032x}?__token__=signed',
            'requestKey': {
                'id': str(_PACK),
                'requestedAssetType': 'TexturePack',
                'encodedContentRepresentationPriorityList': encoded,
            },
            'contentRepresentationSpecifier': representation,
        },
    )


@pytest.mark.parametrize(
    'requested',
    [
        pytest.param([(0, 0), (0, 1), (1, 0), (1, 1), (2, 0), (2, 1)], id='several-qualities'),
        pytest.param([(2, 0), (0, 0), (1, 0)], id='another-order'),
        pytest.param([(2, 1), (0, 0), (2, 0), (1, 1), (0, 1), (1, 0)], id='interleaved'),
        pytest.param([(1, 0)], id='single-slot'),
    ],
)
def test_cache_scraper_reads_texturepack_slots_from_the_request_key(
    requested: list[tuple[int, int]],
) -> None:
    scraper = _enabled_scraper()
    scraper.process_prewarm_response(
        _stream(
            *(
                _texturepack_asset(index, slot, quality)
                for index, (slot, quality) in enumerate(requested)
            )
        )
    )

    slots = {
        int(url.rsplit('/', 1)[-1], 16): metas
        for url, metas in scraper._url_to_texpack_slot.items()  # pyright: ignore[reportPrivateUsage]
    }
    assert slots == {index: {(_PACK, *wanted)} for index, wanted in enumerate(requested)}
