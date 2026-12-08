"""Rules reach original CDN files the client downloads without a visible lookup."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

import fleasion.proxy.addons.learned_locations as learned_module
import fleasion.proxy.addons.texture_stripper as module
from fleasion.proxy.addons.learned_locations import LearnedAsset, LearnedLocations, location_key
from fleasion.proxy.addons.texture_stripper import TextureStripper
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.upstream import UpstreamConnectResult
from fleasion.utils.certs import generate_ca, generate_host_cert, generate_multi_host_cert

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fleasion.config.manager import ConfigManager
    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.utils.json_types import JsonObject

_ASSET_HOST = 'assetdelivery.roblox.com'
_CDN_HOST = 'fts.rbxcdn.com'
_HITSOUND = 287062939
_ORIGINAL_PATH = '/v2/sc1/956b3cf0544df2af0c1657f4b7ebe14d'
_ORIGINAL = f'https://{_CDN_HOST}{_ORIGINAL_PATH}?__token__=signed'
_DESTINATION = 'https://example.net/hitsound.ogg'


class _Config:
    replacements_generation = 0

    def __init__(
        self,
        *,
        replacements: dict[int | str, int] | None = None,
        removals: set[int | str] | None = None,
        cdn: dict[int | str, str] | None = None,
        local: dict[int | str, str] | None = None,
    ) -> None:
        self.replacements: dict[int | str, int] = replacements or {}
        self.removals: set[int | str] = removals or set()
        self.cdn: dict[int | str, str] = cdn or {}
        self.local: dict[int | str, str] = local or {}

    def get_all_replacements(self) -> ReplacementMaps:
        return self.replacements, self.removals, self.cdn, self.local


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def log(self, category: str, message: str) -> None:
        self.lines.append(f'[{category}] {message}')


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv('FLEASION_BLOCK_UNSOLICITED_CDN', raising=False)
    TextureStripper.reset_routes()
    TextureStripper._issued_locations.clear()  # pyright: ignore[reportPrivateUsage]
    TextureStripper._predownloaded.clear()  # pyright: ignore[reportPrivateUsage]
    yield
    TextureStripper.reset_routes()
    TextureStripper._issued_locations.clear()  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> _Log:
    recorder = _Log()
    monkeypatch.setattr(module, 'log_buffer', recorder)
    return recorder


def _stripper(config: _Config, index: LearnedLocations | None = None) -> TextureStripper:
    stripper = TextureStripper(cast('ConfigManager', config))
    stripper.set_learned_locations(index if index is not None else LearnedLocations(None))
    return stripper


def _learned(asset: LearnedAsset, config: _Config) -> TextureStripper:
    index = LearnedLocations(None)
    index.learn(_ORIGINAL, asset)
    return _stripper(config, index)


def _batch(
    stripper: TextureStripper, request: list[dict[str, object]], response: list[dict[str, object]]
) -> None:
    stripper.process_batch_response(
        json.dumps(request).encode(), json.dumps(response).encode(), {}, ''
    )


# Persistent index


def test_location_key_ignores_signed_query() -> None:
    assert location_key(_ORIGINAL) == f'https://{_CDN_HOST}{_ORIGINAL_PATH}'
    assert location_key('http://fts.rbxcdn.com/x') is None
    assert location_key('https://fts.rbxcdn.com/') is None


def test_index_survives_restart_and_ignores_corrupt_files(tmp_path: Path) -> None:
    path = tmp_path / 'asset_locations.json'
    index = LearnedLocations(path, save_delay=60)
    assert index.learn(_ORIGINAL, LearnedAsset(_HITSOUND, None, 3))
    assert not index.learn(f'https://{_CDN_HOST}{_ORIGINAL_PATH}?other', LearnedAsset(_HITSOUND, None, 3))
    index.flush()

    index.remember_type(50, 63)
    index.mark_checked({404})
    index.flush()

    reloaded = LearnedLocations(path)
    assert reloaded.lookup(_ORIGINAL) == (LearnedAsset(_HITSOUND, None, 3),)
    assert reloaded.asset_types({_HITSOUND, 50, 5}) == {_HITSOUND: 3, 50: 63}
    assert reloaded.due({_HITSOUND, 404}) == {_HITSOUND}

    path.write_text('{not json', encoding='utf-8')
    assert LearnedLocations(path).lookup(_ORIGINAL) == ()


def test_forgetting_drops_learned_files_but_keeps_client_request_shapes(tmp_path: Path) -> None:
    path = tmp_path / 'asset_locations.json'
    index = LearnedLocations(path, save_delay=60)
    index.learn(_ORIGINAL, LearnedAsset(_HITSOUND, None, 3))
    index.mark_checked({_HITSOUND})
    index.remember_v3_template('4', {'assetType': 'Mesh'})
    notified: list[bool] = []
    index.subscribe_forgotten(lambda: notified.append(True))

    assert index.forget_locations() == 1
    assert notified == [True]

    # Saved straight away, not after the usual delay
    reloaded = LearnedLocations(path)
    assert reloaded.lookup(_ORIGINAL) == ()
    assert reloaded.asset_types({_HITSOUND}) == {}
    assert reloaded.due({_HITSOUND}) == {_HITSOUND}
    assert reloaded.v3_templates() == {'4': [{'assetType': 'Mesh'}]}


def test_index_keeps_every_asset_sharing_identical_content() -> None:
    index = LearnedLocations(None)
    index.learn(_ORIGINAL, LearnedAsset(1, None, 3))
    index.learn(_ORIGINAL, LearnedAsset(2, None, 3))
    index.learn(_ORIGINAL, LearnedAsset(1, None, 3))
    assert [asset.asset_id for asset in index.lookup(_ORIGINAL)] == [1, 2]


def test_index_drops_least_recently_learned_beyond_limit() -> None:
    index = LearnedLocations(None, limit=2)
    for number in range(3):
        index.learn(f'https://{_CDN_HOST}/hash{number}', LearnedAsset(number + 1))
    assert len(index) == 2
    assert index.lookup(f'https://{_CDN_HOST}/hash0') == ()


def test_index_save_failure_is_retried(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(learned_module, 'log_buffer', _Log())
    blocker = tmp_path / 'file'
    blocker.write_text('', encoding='utf-8')
    path = blocker / 'asset_locations.json'
    index = LearnedLocations(path, save_delay=60)
    index.learn(_ORIGINAL, LearnedAsset(_HITSOUND))
    index.flush()
    assert not path.exists()

    # The failed write stays pending and succeeds once the folder is usable
    blocker.unlink()
    blocker.mkdir()
    index.flush()
    assert LearnedLocations(path).lookup(_ORIGINAL) == (LearnedAsset(_HITSOUND),)


# Learning from lookups


def test_batch_response_teaches_location_by_request_id() -> None:
    stripper = _stripper(_Config())
    _batch(
        stripper,
        [
            {'requestId': 'a', 'assetId': _HITSOUND, 'assetType': 'Audio'},
            {'requestId': 'b', 'assetId': 42, 'assetType': 'Audio'},
        ],
        [
            {'requestId': 'a', 'location': _ORIGINAL, 'assetTypeId': 3},
            # Renumbered or mismatched answers are never paired by position
            {'requestId': 'z', 'location': f'https://{_CDN_HOST}/other'},
        ],
    )
    origin = stripper.location_origin(_CDN_HOST, _ORIGINAL_PATH)
    assert origin == (True, (_HITSOUND,))
    assert stripper.location_origin(_CDN_HOST, '/other') == (True, ())


def test_batch_response_skips_type_mismatch_and_unknown_texturepack_slot() -> None:
    stripper = _stripper(_Config())
    _batch(
        stripper,
        [
            {'requestId': 'a', 'assetId': 5, 'assetType': 'Audio'},
            {'requestId': 'b', 'assetId': 6, 'assetTypeId': 63},
            {'requestId': 'c', 'assetId': 7, 'assetTypeId': 63, 'requestedBuildType': 'Normal'},
        ],
        [
            {'requestId': 'a', 'location': f'https://{_CDN_HOST}/a', 'assetTypeId': 4},
            {'requestId': 'b', 'location': f'https://{_CDN_HOST}/b'},
            {'requestId': 'c', 'location': f'https://{_CDN_HOST}/c'},
        ],
    )
    assert stripper.location_origin(_CDN_HOST, '/a')[1] == ()
    assert stripper.location_origin(_CDN_HOST, '/b')[1] == ()
    assert stripper.location_origin(_CDN_HOST, '/c')[1] == (7,)


@pytest.mark.parametrize(
    ('location', 'body'),
    [
        (_ORIGINAL, b''),
        ('', json.dumps({'locations': [{'location': _ORIGINAL}], 'assetTypeId': 3}).encode()),
    ],
)
def test_direct_response_teaches_location(location: str, body: bytes) -> None:
    stripper = _stripper(_Config())
    stripper.learn_direct_response(f'/v1/asset?id={_HITSOUND}', location, body)
    assert stripper.location_origin(_CDN_HOST, _ORIGINAL_PATH) == (True, (_HITSOUND,))


def test_replaced_original_is_learned_but_not_handed_out() -> None:
    config = _Config(cdn={_HITSOUND: _DESTINATION})
    stripper = _stripper(config)
    stripper.set_synthetic_cdn_default(True)
    request = json.dumps([{'requestId': 'a', 'assetId': _HITSOUND, 'assetType': 'Audio'}]).encode()
    outbound = stripper.process_batch_request(request, {}, config.get_all_replacements(), 'b')
    sent = outbound[0] if isinstance(outbound, tuple) else outbound
    response = json.dumps([{'requestId': 'a', 'location': _ORIGINAL, 'assetTypeId': 3}]).encode()
    rewritten = stripper.process_batch_response(sent, response, {}, 'b')
    assert rewritten is not None
    assert _ORIGINAL_PATH.encode() not in rewritten
    # The client only ever saw the durable replacement URL
    assert stripper.location_origin(_CDN_HOST, _ORIGINAL_PATH) == (False, (_HITSOUND,))


def test_removed_asset_teaches_the_clients_own_file() -> None:
    config = _Config(removals={_HITSOUND})
    stripper = _stripper(config)
    request = json.dumps(
        [
            {'requestId': 'arm', 'assetId': _HITSOUND, 'assetType': 'Mesh'},
            {'requestId': 'keep', 'assetId': 12, 'assetType': 'Image'},
        ]
    ).encode()
    outbound = stripper.process_batch_request(request, {}, config.get_all_replacements(), 'b')
    sent = outbound[0] if isinstance(outbound, tuple) else outbound
    upstream = json.dumps(
        [
            {'requestId': 'keep', 'location': f'https://{_CDN_HOST}/keep', 'assetTypeId': 1},
            {'requestId': 'arm', 'location': _ORIGINAL, 'assetTypeId': 4},
        ]
    ).encode()
    response = stripper.process_batch_response(sent, upstream, {}, 'b')
    assert response is not None
    assert _ORIGINAL_PATH.encode() not in response
    assert stripper.location_origin(_CDN_HOST, _ORIGINAL_PATH) == (False, (_HITSOUND,))
    # A later bulk download of that exact file is refused like the batch entry
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('deny', '404')


def test_rewritten_direct_response_is_learned_but_not_handed_out() -> None:
    stripper = _stripper(_Config())
    stripper.learn_direct_response(f'/v1/asset?id={_HITSOUND}', _ORIGINAL, b'', handed_out=False)
    assert stripper.location_origin(_CDN_HOST, _ORIGINAL_PATH) == (False, (_HITSOUND,))


# Applying rules to direct downloads


def test_learned_download_receives_current_rule_every_time(log: _Log) -> None:
    stripper = _learned(LearnedAsset(_HITSOUND, None, 3), _Config(cdn={_HITSOUND: _DESTINATION}))
    for _ in range(3):
        assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('cdn', _DESTINATION)
    assert stripper.has_cdn_route(_CDN_HOST, _ORIGINAL_PATH)
    # Announced once, not on every download
    assert len(log.lines) == 1
    assert str(_HITSOUND) in log.lines[0]


def test_learned_download_without_rule_is_untouched() -> None:
    stripper = _learned(LearnedAsset(_HITSOUND, None, 3), _Config(cdn={1: _DESTINATION}))
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) is None
    assert not stripper.has_cdn_route(_CDN_HOST, _ORIGINAL_PATH)


def test_learned_removal_is_denied_unless_replaced() -> None:
    asset = LearnedAsset(_HITSOUND, None, 3)
    assert _learned(asset, _Config(removals={_HITSOUND})).check_cdn_request(
        _CDN_HOST, _ORIGINAL_PATH
    ) == ('deny', '404')
    replaced = _Config(removals={_HITSOUND}, cdn={_HITSOUND: _DESTINATION})
    assert _learned(asset, replaced).check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == (
        'cdn',
        _DESTINATION,
    )


def test_exact_rule_beats_type_rule(tmp_path: Path) -> None:
    sound = tmp_path / 'all-audio.ogg'
    sound.write_bytes(b'OGG')
    asset = LearnedAsset(_HITSOUND, None, 3)
    by_type = _Config(local={'Audio': str(sound)})
    assert _learned(asset, by_type).check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == (
        'local',
        str(sound),
    )
    exact = _Config(local={3: str(sound)}, removals={_HITSOUND})
    assert _learned(asset, exact).check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('deny', '404')


def test_learned_swap_uses_predownload_or_direct_endpoint(tmp_path: Path) -> None:
    asset = LearnedAsset(_HITSOUND, None, 3)
    swap = _Config(replacements={_HITSOUND: 999})
    assert _learned(asset, swap).check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == (
        'cdn',
        f'https://assetdelivery.roblox.com/v1/asset?id={_HITSOUND}',
    )
    private = tmp_path / '999.ogg'
    private.write_bytes(b'OGG')
    TextureStripper._predownloaded[999] = str(private)  # pyright: ignore[reportPrivateUsage]
    assert _learned(asset, swap).check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == (
        'local',
        str(private),
    )


def test_learned_animation_detects_rig_and_converted_files_pass(tmp_path: Path) -> None:
    animation = tmp_path / 'walk.rbxm'
    animation.write_bytes(b'ANIM')
    assert _learned(LearnedAsset(11, None, 24), _Config(local={11: str(animation)})).check_cdn_request(
        _CDN_HOST, _ORIGINAL_PATH
    ) == ('anim_rig', (str(animation), 'any'))

    mesh = tmp_path / 'part.obj'
    mesh.write_bytes(b'v 0 0 0')
    assert (
        _learned(LearnedAsset(12, None, 4), _Config(local={12: str(mesh)})).check_cdn_request(
            _CDN_HOST, _ORIGINAL_PATH
        )
        is None
    )
    assert (
        _learned(LearnedAsset(13, None, 39), _Config(cdn={13: _DESTINATION})).check_cdn_request(
            _CDN_HOST, _ORIGINAL_PATH
        )
        is None
    )


def test_learned_texturepack_slot_uses_slot_rule() -> None:
    config = _Config(cdn={'50:1': _DESTINATION, 50: 'https://example.net/whole.png'})
    stripper = _learned(LearnedAsset(50, 1, 63), config)
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('cdn', _DESTINATION)


def test_shared_file_needs_every_asset_to_agree() -> None:
    # Two TexturePacks with byte-identical normal maps share one path
    index = LearnedLocations(None)
    index.learn(_ORIGINAL, LearnedAsset(51, 1, 63))
    index.learn(_ORIGINAL, LearnedAsset(50, 1, 63))
    one_removed = _stripper(_Config(removals={50}), index)
    assert one_removed.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) is None

    both_removed = _stripper(_Config(removals={50, 51}), index)
    assert both_removed.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('deny', '404')


def test_url_handed_out_under_current_rules_is_left_alone() -> None:
    config = _Config(removals={_HITSOUND})
    stripper = _learned(LearnedAsset(_HITSOUND, None, 3), config)
    stripper.note_issued_location(_ORIGINAL)
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) is None

    # A rule change since then reaches the file again
    config.replacements_generation += 1
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('deny', '404')


def test_filtered_assets_are_left_to_their_batch_route() -> None:
    class _Filtered(_Config):
        def get_filtered_replacements(self) -> dict[int | str, tuple[object, ...]]:
            return {_HITSOUND: (object(),)}

    stripper = _learned(LearnedAsset(_HITSOUND, None, 3), _Filtered(cdn={_HITSOUND: _DESTINATION}))
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) is None


# Looking up rule targets ahead of time


class _Scraper:
    def __init__(self, answers: dict[str, bytes]) -> None:
        self.answers = answers
        self.paths: list[str] = []
        self.headers: list[dict[str, str] | None] = []
        self.posted: list[object] = []

    def get_roblosecurity(self, *, wait: bool = False) -> str | None:
        del wait
        return 'cookie'

    def https_get(
        self, hostname: str, path: str, *, extra_headers: dict[str, str] | None = None
    ) -> bytes | None:
        assert hostname == _ASSET_HOST
        self.paths.append(path)
        self.headers.append(extra_headers)
        return self.answers.get(path)

    def https_post_json(
        self,
        hostname: str,
        path: str,
        body: bytes,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> bytes | None:
        assert hostname == _ASSET_HOST
        self.paths.append(path)
        self.headers.append(extra_headers)
        self.posted.append(json.loads(body))
        return self.answers.get(path)


class _BatchScraper(_Scraper):
    """Answers each posted V3 entry from a per-request-ID table."""

    def __init__(self, items: dict[str, dict[str, object]]) -> None:
        super().__init__({})
        self.items = items

    def https_post_json(
        self,
        hostname: str,
        path: str,
        body: bytes,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> bytes | None:
        super().https_post_json(hostname, path, body, extra_headers=extra_headers)
        entries = cast('dict[str, list[dict[str, object]]]', json.loads(body))['assets']
        answers = [
            {'requestId': entry['requestId'], **self.items[str(entry['requestId'])]}
            for entry in entries
            if str(entry['requestId']) in self.items
        ]
        return json.dumps({'assets': answers}).encode()


_DENIED: dict[str, object] = {'errors': [{'code': 'PERMISSION_DENIED'}]}


def _default_entry(asset_id: int) -> dict[str, object]:
    return {'requestId': str(asset_id), 'asset': {'assetId': asset_id}, 'version': {'stable': {}}}


def _prelearn(stripper: TextureStripper, scraper: _Scraper, config: _Config) -> None:
    prelearn = stripper._prelearn_rule_locations  # pyright: ignore[reportPrivateUsage]
    prelearn(cast('module._CacheScraperLike', scraper), config.get_all_replacements())  # pyright: ignore[reportPrivateUsage]


def test_prelearn_batches_rule_targets_and_skips_recent_ones() -> None:
    scraper = _BatchScraper({
        str(_HITSOUND): {'assetTypeId': 3, 'locations': [{'location': _ORIGINAL}]},
        '77': {'assetTypeId': 1, 'location': f'https://{_CDN_HOST}/known'},
        '404': _DENIED,
        '50': {'assetTypeId': 63, 'location': f'https://{_CDN_HOST}/manifest'},
    })
    index = LearnedLocations(None)
    index.learn(f'https://{_CDN_HOST}/known', LearnedAsset(77))
    config = _Config(
        cdn={_HITSOUND: _DESTINATION, 'Audio': _DESTINATION, '50:1': _DESTINATION},
        removals={77, 404, 99205746879920517696},
    )
    _prelearn(_stripper(config, index), scraper, config)

    # Targets learned from the client's own batches are looked up too
    assert scraper.paths == ['/v3/assets/batch']
    assert scraper.posted == [
        {'assets': [_default_entry(i) for i in (50, 77, 404, _HITSOUND)]}
    ]
    assert scraper.headers[0] == {'Cookie': '.ROBLOSECURITY=cookie;'}
    assert index.lookup(_ORIGINAL) == (LearnedAsset(_HITSOUND, None, 3),)
    assert index.lookup(f'https://{_CDN_HOST}/manifest') == ()
    assert index.asset_types({50, 77}) == {50: 63, 77: 1}

    # A proxy restart or client switch builds a new stripper; answered targets,
    # refusals included, are not asked about again
    _prelearn(_stripper(config, index), scraper, config)
    assert len(scraper.posted) == 1


def test_unanswered_targets_are_retried_next_run() -> None:
    scraper = _BatchScraper({str(_HITSOUND): {'assetTypeId': 3, 'location': _ORIGINAL}})
    index = LearnedLocations(None)
    config = _Config(removals={_HITSOUND, 404})
    _prelearn(_stripper(config, index), scraper, config)
    assert index.due({_HITSOUND, 404}) == {404}


def test_looked_up_targets_are_rechecked_after_a_day(monkeypatch: pytest.MonkeyPatch) -> None:
    index = LearnedLocations(None)
    index.mark_checked({404})
    assert index.due({404}) == set()
    later = learned_module.time.time() + 25 * 3600
    monkeypatch.setattr(learned_module.time, 'time', lambda: later)
    assert index.due({404}) == {404}


_MESH_TEMPLATE: JsonObject = {
    'assetType': 'Mesh',
    'contentRepresentationPriorityList': 'W3siZm9ybWF0IjoibWVzaCIsIm1ham9yVmVyc2lvbiI6IjcifV0=',
}


def test_v3_lookup_teaches_how_the_client_asks_for_each_type(tmp_path: Path) -> None:
    path = tmp_path / 'asset_locations.json'
    index = LearnedLocations(path, save_delay=60)
    config = _Config()
    stripper = _stripper(config, index)
    request = json.dumps(
        [{'requestId': 'm', 'assetId': 12, **_MESH_TEMPLATE}]
    ).encode()
    outbound = stripper.process_batch_request(request, {}, config.get_all_replacements(), 'v3')
    sent = outbound[0] if isinstance(outbound, tuple) else outbound
    stripper.mark_v3_batch('v3')
    stripper.process_batch_response(
        sent, json.dumps([{'requestId': 'm', 'location': _ORIGINAL}]).encode(), {}, 'v3'
    )
    assert index.v3_templates() == {'4': [_MESH_TEMPLATE]}
    index.flush()
    assert LearnedLocations(path).v3_templates() == {'4': [_MESH_TEMPLATE]}


def test_client_file_prelearn_replays_the_clients_request() -> None:
    client_file = f'https://{_CDN_HOST}/mesh-v7'
    answer = json.dumps(
        {'assets': [{'requestId': '10/4/0', 'locations': [{'location': client_file}]}]}
    ).encode()
    scraper = _Scraper({'/v3/assets/batch': answer})
    index = LearnedLocations(None)
    index.learn(f'https://{_CDN_HOST}/mesh-v4', LearnedAsset(10, None, 4))
    index.remember_v3_template('4', dict(_MESH_TEMPLATE))
    config = _Config(removals={10})
    stripper = _stripper(config, index)

    prelearn = stripper._prelearn_client_files  # pyright: ignore[reportPrivateUsage]
    prelearn(cast('module._CacheScraperLike', scraper))  # pyright: ignore[reportPrivateUsage]
    assert scraper.posted == [
        {'assets': [{**_MESH_TEMPLATE, 'requestId': '10/4/0', 'asset': {'assetId': 10}}]}
    ]
    assert index.lookup(client_file) == (LearnedAsset(10, None, 4),)
    assert stripper.check_cdn_request(_CDN_HOST, '/mesh-v7') == ('deny', '404')

    prelearn(cast('module._CacheScraperLike', scraper))  # pyright: ignore[reportPrivateUsage]
    assert len(scraper.posted) == 1


def _image_shape(fidelity: str) -> JsonObject:
    return {
        'assetType': 'Image',
        'representation': {
            'priorityList': [{'format': 'ktx2', 'majorVersion': '8', 'fidelity': fidelity}]
        },
    }


def test_alternating_client_request_shapes_are_each_replayed_once() -> None:
    # Some clients ask for images at two qualities, switching between batches
    low, high = _image_shape('/////AE='), _image_shape('/////AM=')
    scraper = _BatchScraper({
        '10/1/0': {'assetTypeId': 1, 'location': f'https://{_CDN_HOST}/image-file'}
    })
    index = LearnedLocations(None)
    index.remember_type(10, 1)
    stripper = _stripper(_Config(removals={10}), index)
    prelearn = stripper._prelearn_client_files  # pyright: ignore[reportPrivateUsage]

    assert index.remember_v3_template('1', low)
    prelearn(cast('module._CacheScraperLike', scraper), template_keys={'1'})  # pyright: ignore[reportPrivateUsage]
    assert index.remember_v3_template('1', high)
    prelearn(cast('module._CacheScraperLike', scraper), template_keys={'1'})  # pyright: ignore[reportPrivateUsage]
    sent = [
        cast('list[dict[str, object]]', cast('dict[str, object]', batch)['assets'])
        for batch in scraper.posted
    ]
    assert [[entry['representation'] for entry in batch] for batch in sent] == [
        [low['representation']],
        [high['representation']],
    ]

    # Switching back and forth is neither new nor replayed again
    for shape in (low, high, low, high):
        assert not index.remember_v3_template('1', shape)
    prelearn(cast('module._CacheScraperLike', scraper))  # pyright: ignore[reportPrivateUsage]
    assert len(scraper.posted) == 2
    assert index.v3_templates() == {'1': [high, low]}


def test_request_shapes_are_bounded_and_old_files_load(tmp_path: Path) -> None:
    index = LearnedLocations(None)
    shapes = [_image_shape(f'/////A{letter}=') for letter in 'ABCDEF']
    for shape in shapes:
        index.remember_v3_template('1', shape)
    assert index.v3_templates() == {'1': shapes[:1:-1]}

    # Files saved before shapes were listed kept one shape per key
    path = tmp_path / 'asset_locations.json'
    path.write_text(
        json.dumps({'version': 1, 'locations': {}, 'v3_templates': {'4': _MESH_TEMPLATE}}),
        encoding='utf-8',
    )
    assert LearnedLocations(path).v3_templates() == {'4': [_MESH_TEMPLATE]}


def _texpack_slot(fidelity: str) -> JsonObject:
    return {
        'assetType': 'TexturePack',
        'representation': {
            'priorityList': [{'format': 'ktx2', 'majorVersion': '8', 'fidelity': fidelity}]
        },
    }


# Roblox TexturePack fidelity bytes 0040, 2040 and 4040: color, normal and ORM
_TEXPACK_SLOTS: tuple[JsonObject, ...] = (
    _texpack_slot('AEA='),
    _texpack_slot('IEA='),
    _texpack_slot('QEA='),
)


def test_v3_texturepack_slots_teach_files_and_per_slot_templates() -> None:
    index = LearnedLocations(None)
    config = _Config()
    stripper = _stripper(config, index)
    request = json.dumps([
        {'requestId': str(slot), 'assetId': 50, **template}
        for slot, template in enumerate(_TEXPACK_SLOTS)
    ]).encode()
    outbound = stripper.process_batch_request(request, {}, config.get_all_replacements(), 'v3')
    sent = outbound[0] if isinstance(outbound, tuple) else outbound
    stripper.mark_v3_batch('v3')
    response = [
        {'requestId': str(slot), 'assetTypeId': 63, 'location': f'https://{_CDN_HOST}/slot{slot}'}
        for slot in range(3)
    ]
    stripper.process_batch_response(sent, json.dumps(response).encode(), {}, 'v3')

    for slot in range(3):
        assert index.lookup(f'https://{_CDN_HOST}/slot{slot}') == (LearnedAsset(50, slot, 63),)
    assert index.v3_templates() == {
        f'63:{slot}': [template] for slot, template in enumerate(_TEXPACK_SLOTS)
    }


def test_client_file_prelearn_replays_each_texturepack_slot() -> None:
    scraper = _BatchScraper({
        f'50/63:{slot}/{slot}': {'assetTypeId': 63, 'location': f'https://{_CDN_HOST}/slot{slot}'}
        for slot in range(3)
    })
    index = LearnedLocations(None)
    index.remember_type(50, 63)
    for slot, template in enumerate(_TEXPACK_SLOTS):
        index.remember_v3_template(f'63:{slot}', dict(template))
    stripper = _stripper(_Config(removals={50}), index)

    prelearn = stripper._prelearn_client_files  # pyright: ignore[reportPrivateUsage]
    prelearn(cast('module._CacheScraperLike', scraper))  # pyright: ignore[reportPrivateUsage]
    for slot in range(3):
        assert index.lookup(f'https://{_CDN_HOST}/slot{slot}') == (LearnedAsset(50, slot, 63),)
    assert stripper.check_cdn_request(_CDN_HOST, '/slot1') == ('deny', '404')


def test_learned_texturepack_slot_removal_keeps_the_pack_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(TextureStripper, '_get_blank_ktx2_path', staticmethod(lambda: '/blank.ktx2'))
    stripper = _learned(LearnedAsset(50, 1, 63), _Config(removals={'50:1'}))
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('local', '/blank.ktx2')

    swapped = _learned(LearnedAsset(50, 1, 63), _Config(replacements={50: 60}, removals={'TexturePack'}))
    assert swapped.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) is None


def test_config_changes_schedule_prelearn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasion.config import manager as config_module

    monkeypatch.setattr(config_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    config = config_module.ConfigManager()
    calls: list[str] = []

    def listener() -> None:
        calls.append('changed')

    config.subscribe_replacement_changes(listener)
    config.set_replacement_rules('Default', [])
    assert calls
    config.unsubscribe_replacement_changes(listener)
    calls.clear()
    config.set_replacement_rules('Default', [])
    assert not calls


def test_forgotten_index_is_learned_again_in_the_same_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, '_PRELEARN_DEBOUNCE_SECONDS', 0.01)
    scraper = _BatchScraper({str(_HITSOUND): {'assetTypeId': 3, 'location': _ORIGINAL}})
    config = _Config(removals={_HITSOUND})
    index = LearnedLocations(None)
    stripper = _stripper(config, index)
    stripper.set_cache_scraper(cast('CacheScraper', scraper))
    index.subscribe_forgotten(stripper.relearn)
    _prelearn(stripper, scraper, config)
    assert index.lookup(_ORIGINAL)

    index.forget_locations()
    timer = stripper._prelearn_timer  # pyright: ignore[reportPrivateUsage]
    assert timer is not None
    timer.join(2)
    assert len(scraper.posted) == 2
    assert index.lookup(_ORIGINAL) == (LearnedAsset(_HITSOUND, None, 3),)


def test_scheduled_prelearn_runs_once_after_edits_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, '_PRELEARN_DEBOUNCE_SECONDS', 0.05)
    scraper = _BatchScraper({'404': _DENIED})
    config = _Config(removals={404})
    stripper = _stripper(config, LearnedLocations(None))
    stripper.set_cache_scraper(cast('CacheScraper', scraper))
    for _ in range(3):
        stripper.schedule_prelearn()
    timer = stripper._prelearn_timer  # pyright: ignore[reportPrivateUsage]
    assert timer is not None
    timer.join(2)
    assert len(scraper.posted) == 1


# Unsolicited download experiment


def test_unsolicited_blocking_is_opt_in() -> None:
    stripper = _stripper(_Config())
    assert not stripper.blocks_unsolicited_cdn
    assert stripper.check_cdn_request(_CDN_HOST, '/never-looked-up') is None


def test_unsolicited_downloads_are_refused_until_handed_out(
    monkeypatch: pytest.MonkeyPatch, log: _Log
) -> None:
    monkeypatch.setenv('FLEASION_BLOCK_UNSOLICITED_CDN', '1')
    stripper = _stripper(_Config())
    assert stripper.blocks_unsolicited_cdn
    assert stripper.has_cdn_route(_CDN_HOST, _ORIGINAL_PATH)
    for _ in range(3):
        assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) == ('deny', '403')
    # Summarised once per interval, not once per refusal
    assert len(log.lines) == 1

    _batch(
        stripper,
        [{'requestId': 'a', 'assetId': _HITSOUND}],
        [{'requestId': 'a', 'location': _ORIGINAL}],
    )
    assert stripper.check_cdn_request(_CDN_HOST, _ORIGINAL_PATH) is None
    # The URL lists themselves may come from contentdelivery
    assert stripper.check_cdn_request('contentdelivery.roblox.com', '/manifest') is None


# Live proxy


class _Writer:
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    def is_closing(self) -> bool:
        return False


class _Harness:
    """A live proxy whose upstreams answer with one canned response."""

    def __init__(self, tmp_path: Path, stripper: TextureStripper, upstream: bytes) -> None:
        hosts = {_ASSET_HOST, _CDN_HOST}
        self.ca, key = generate_ca(tmp_path)
        self.proxy = FleasionProxy(
            texture_stripper=stripper,
            cache_scraper=cast('CacheScraper', SimpleNamespace(enabled=False)),
            host_certs={host: generate_host_cert(host, self.ca, key, tmp_path) for host in hosts},
            default_cert=generate_multi_host_cert('harness', hosts, self.ca, key, tmp_path),
            upstream_endpoints={},
            explicit_proxy=True,
            port=0,
        )
        self.upstream = upstream
        self.upstream_hosts: list[str] = []
        self.port = 0

    async def _connect(self, host: str, **_kwargs: object) -> UpstreamConnectResult:
        self.upstream_hosts.append(host)
        reader = asyncio.StreamReader()
        reader.feed_data(self.upstream)
        reader.feed_eof()
        return UpstreamConnectResult(
            reader=reader,
            writer=cast('asyncio.StreamWriter', _Writer()),
            endpoint='stub',
            method='stub',
        )

    async def start(self) -> None:
        self.proxy.__dict__['_connect_upstream'] = self._connect
        await self.proxy.start()
        sockets = cast('list[socket.socket]', getattr(self.proxy.__dict__['_server'], 'sockets'))
        self.port = sockets[0].getsockname()[1]

    async def get(self, host: str, path: str) -> bytes:
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write(f'CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n'.encode())
        await writer.drain()
        assert (await reader.readuntil(b'\r\n\r\n')).startswith(b'HTTP/1.1 200 ')
        ctx = ssl.create_default_context(cafile=str(self.ca))
        await writer.start_tls(ctx, server_hostname=host)
        writer.write(f'GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
        await writer.drain()
        response = await asyncio.wait_for(reader.read(), timeout=4)
        writer.close()
        await writer.wait_closed()
        return response


def test_proxy_learns_direct_redirect_then_applies_removal(tmp_path: Path) -> None:
    config = _Config()
    stripper = _stripper(config)
    redirect = (
        f'HTTP/1.1 302 Found\r\nLocation: {_ORIGINAL}\r\n'
        'Content-Length: 0\r\nConnection: close\r\n\r\n'.encode()
    )
    harness = _Harness(tmp_path, stripper, redirect)

    async def run() -> None:
        await harness.start()
        try:
            response = await harness.get(_ASSET_HOST, f'/v1/asset?id={_HITSOUND}')
            assert response.startswith(b'HTTP/1.1 302')
            assert stripper.location_origin(_CDN_HOST, _ORIGINAL_PATH) == (True, (_HITSOUND,))

            # Once removed, the client's direct download of the same file is refused locally
            config.removals.add(_HITSOUND)
            config.replacements_generation += 1
            denied = await harness.get(_CDN_HOST, f'{_ORIGINAL_PATH}?__token__=fresh')
            assert denied.startswith(b'HTTP/1.1 404')
            assert harness.upstream_hosts == [_ASSET_HOST]
        finally:
            await harness.proxy.stop()

    asyncio.run(run())
