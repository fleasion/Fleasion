"""Replacement routes go to the right asset, and last exactly as long as their rules."""

from __future__ import annotations

import json
import threading
import time
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

import pytest

from fleasion.config.replacement_filters import FilteredRoute, ReplacementFilter
from fleasion.config.types import ReplacementMode
from fleasion.proxy.addons.texture_stripper import AnimCandidate, TextureStripper
from fleasion.proxy.addons.texture_stripper import meshes, textures
from fleasion.proxy.session.features.cdn import CdnReplacements
from libfleasion import animation
from libfleasion.animation import Rig
from tests.proxy_fakes import StaticReplacements, cdn_route, use_replacements

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.addons.texture_stripper.scraper import CacheScraperLike
    from fleasion.proxy.assets.texpack_slots import AssetKey

_CDN = 'fts.rbxcdn.com'
_SLOTS = ('color', 'normal', 'orm')


@pytest.fixture(autouse=True)
def _unconverted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve TexturePack maps as their files are, so routes name them."""

    def as_is(local_path: str, map_index: int | None = None) -> str:
        del map_index
        return local_path

    monkeypatch.setattr(textures, 'convert_texpack_local', as_is)
    monkeypatch.setattr(textures, 'blank_ktx2_path', lambda: 'blank.ktx2')


def _maps(
    *,
    ids: dict[AssetKey, int] | None = None,
    removals: set[AssetKey] | None = None,
    cdn: dict[AssetKey, str] | None = None,
    local: dict[AssetKey, str] | None = None,
) -> ReplacementMaps:
    return ids or {}, removals or set(), cdn or {}, local or {}


def _stripper(maps: ReplacementMaps, *, durable: bool = True) -> TextureStripper:
    stripper = TextureStripper(StaticReplacements(maps))
    stripper.set_synthetic_cdn_default(durable)
    return stripper


def _pack(asset_id: int) -> list[dict[str, object]]:
    return [
        {
            'assetId': asset_id,
            'assetType': 'TexturePack',
            'requestId': f'{asset_id}-{name}',
            'requestedBuildType': name,
        }
        for name in _SLOTS
    ]


def _batch(
    stripper: TextureStripper, entries: list[dict[str, object]], batch: str = 'batch'
) -> tuple[list[dict[str, object]], list[str]]:
    """Send a batch, and return what Roblox is asked for and the locations the game gets."""
    sent, _ = stripper.process_batch_request(json.dumps(entries).encode(), {}, batch)
    outbound = cast('list[dict[str, object]]', json.loads(sent))
    response = json.dumps(
        [
            {'requestId': entry['requestId'], 'location': f'https://{_CDN}/{entry["requestId"]}'}
            for entry in outbound
        ]
    ).encode()
    rewritten = stripper.process_batch_response(sent, response, {}, batch)
    stripper.discard_batch(batch)
    items = cast('list[dict[str, str]]', json.loads(rewritten or response))
    return outbound, [item['location'] for item in items]


def _local_copy(asset_id: int) -> str:
    return f'{asset_id}.dat'


def _needs_no_check(_targets: object) -> bool:
    return False


def _served(stripper: TextureStripper, location: str) -> object:
    match = cdn_route(stripper, _CDN, urlsplit(location).path)
    return None if match is None else match[1]


#
# Queued routes
#


def test_a_failed_batch_leaves_no_filtered_route_waiting() -> None:
    route = FilteredRoute(ReplacementFilter(max_seconds=1), ReplacementMode.LOCAL, 'click.ogg')
    stripper = TextureStripper(StaticReplacements(_maps(), {3: (route,)}))
    body = b'[{"requestId": "a", "assetId": 1, "assetType": "Audio"}]'
    stripper.process_batch_request(body, {}, 'failed')
    stripper.process_batch_request(body, {}, 'other')

    stripper.discard_batch('failed')
    assert stripper.has_pending()
    stripper.discard_batch('other')
    assert not stripper.has_pending()


#
# Specificity
#


@pytest.mark.parametrize(
    'broad',
    [
        _maps(local={'TexturePack:0': 'broad.png'}),
        _maps(cdn={'TexturePack:0': 'https://example.com/broad.ktx2'}),
        _maps(local={63: 'broad.png'}),
        _maps(removals={'TexturePack:0'}),
    ],
    ids=['slot file', 'slot URL', 'type file', 'slot removal'],
)
def test_an_exact_id_swap_beats_broader_rules(broad: ReplacementMaps) -> None:
    ids, removals, cdn, local = broad
    stripper = _stripper(({**ids, 111: 222}, removals, cdn, local))

    outbound, locations = _batch(stripper, _pack(111))

    assert [entry['assetId'] for entry in outbound] == [222, 222, 222]
    assert locations == [f'https://{_CDN}/111-{name}' for name in _SLOTS]
    assert [_served(stripper, location) for location in locations] == [None, None, None]


@pytest.mark.parametrize('exact', ['swap', 'file'])
def test_broad_channel_rules_leave_an_asset_with_its_own_rule_alone(
    exact: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[object] = []

    def build(pack_id: object, channels: dict[object, object], **_kwargs: object) -> str:
        built.append((pack_id, list(channels.values())))
        return 'composite.ktx2'

    local: dict[AssetKey, str] = {'TexturePack:3': 'rough.png'}
    if exact == 'file':
        local[111] = 'whole.png'
    stripper = _stripper(_maps(ids={111: 222} if exact == 'swap' else {}, local=local))
    monkeypatch.setattr(stripper.orm, 'build', build)

    _, locations = _batch(stripper, _pack(111))
    expected = None if exact == 'swap' else 'whole.png'
    assert [_served(stripper, location) for location in locations] == [expected] * 3
    assert built == []

    # Every other pack still gets the broad rule, and so does the pack's own channel rule
    _, locations = _batch(stripper, _pack(333), 'other')
    assert _served(stripper, locations[2]) == 'composite.ktx2'
    local['111:4'] = 'glow.png'
    use_replacements(stripper, _maps(ids={111: 222}, local=dict(local)))
    _, locations = _batch(stripper, _pack(111), 'own')
    assert _served(stripper, locations[2]) == 'composite.ktx2'
    assert built[-1] == (111, ['glow.png'])


def test_a_rule_for_a_shared_map_applies_to_every_pack_using_it() -> None:
    class _Scraper:
        texpack_subasset_lookup = {5: ((10, 0), (20, 1))}

    stripper = _stripper(_maps(local={5: 'map.png'}))
    stripper.set_cache_scraper(cast('CacheScraperLike', _Scraper()))

    _, locations = _batch(stripper, [*_pack(10), *_pack(20)])

    assert [_served(stripper, location) for location in locations] == [
        'map.png', None, None, None, 'map.png', None
    ]  # fmt: skip


@pytest.mark.parametrize('key', [111, '111:0'], ids=['whole pack', 'slot'])
def test_an_entry_an_id_rule_swapped_gets_no_other_route_without_a_request_id(
    key: AssetKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    maps = _maps(ids={key: 222}, local={'TexturePack:0': 'slot.png'})
    stripper = _slot_stripper(maps, monkeypatch)
    entries = [
        {'assetId': asset_id, 'assetType': 'TexturePack', 'requestedBuildType': 'color'}
        for asset_id in (111, 555)
    ]
    sent, scraped = stripper.process_batch_request(json.dumps(entries).encode(), {}, 'batch')
    assert [entry['assetId'] for entry in json.loads(sent)] == [222, 555]
    assert [entry['assetId'] for entry in json.loads(scraped)] == [111, 555]

    response = json.dumps([{'location': f'https://{_CDN}/{name}'} for name in 'ab']).encode()
    rewritten = stripper.process_batch_response(sent, response, {}, 'batch')
    assert rewritten is not None
    swapped, plain = (item['location'] for item in json.loads(rewritten))
    assert swapped == f'https://{_CDN}/a'
    assert _served(stripper, plain) == 'slot.png'


def test_two_batches_noticing_one_change_drop_the_old_routes_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stripper = _stripper(_maps())
    use_replacements(stripper, _maps(local={111: 'mesh.obj'}))
    reset_routes = stripper.reset_routes
    resetting = threading.Event()
    resets: list[str] = []

    def slow_reset(reason: str = '') -> dict[str, int]:
        resets.append(reason)
        resetting.set()
        time.sleep(0.2)
        return reset_routes(reason)

    monkeypatch.setattr(stripper, 'reset_routes', slow_reset)
    entry = b'[{"assetId": 111, "assetType": "Mesh", "requestId": "a"}]'
    first = threading.Thread(target=stripper.process_batch_request, args=(entry, {}, 'first'))
    first.start()
    assert resetting.wait(5)
    stripper.process_batch_request(entry, {}, 'second')
    first.join(5)

    assert len(resets) == 1
    assert set(stripper.routes.pending) == {'first_a', 'second_a'}


#
# Slot URLs that outlived their route
#


@pytest.mark.parametrize(
    ('maps', 'slot', 'served'),
    [
        (_maps(ids={'111:0': 333}), 0, '333.dat'),
        (_maps(ids={'TexturePack:1': 333}), 1, '333.dat'),
        (_maps(removals={'111:1'}), 1, 'blank.ktx2'),
        (_maps(local={5: 'map.png'}), 1, 'map.png'),
        (_maps(cdn={'111:0': 'https://example.com/a.png'}), 0, 'downloaded.png'),
        (_maps(cdn={'111:0': 'https://example.com/a.ktx2'}), 0, 'https://example.com/a.ktx2'),
        (_maps(local={'111:0': 'slot.png'}), 0, 'slot.png'),
    ],
    ids=['slot ID', 'wildcard ID', 'removed', 'map ID', 'converted URL', 'plain URL', 'file'],
)
def test_an_old_slot_url_keeps_working_after_an_unrelated_change(
    maps: ReplacementMaps, slot: int, served: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stripper = _slot_stripper(maps, monkeypatch)
    _, locations = _batch(stripper, _pack(111))
    _check_old_slot_url(stripper, maps, locations[slot], served)


@pytest.mark.parametrize(
    ('maps', 'served'),
    [(_maps(ids={'111:0': 333}), '333.dat'), (_maps(removals={'111:0'}), 'blank.ktx2')],
    ids=['slot ID', 'removed'],
)
def test_an_old_slot_url_keeps_its_slot_when_the_batch_named_no_type(
    maps: ReplacementMaps, served: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stripper = _slot_stripper(maps, monkeypatch)
    untyped = [
        {key: value for key, value in entry.items() if key != 'assetType'} for entry in _pack(111)
    ]
    _, locations = _batch(stripper, untyped)
    _check_old_slot_url(stripper, maps, locations[0], served)


def _slot_stripper(maps: ReplacementMaps, monkeypatch: pytest.MonkeyPatch) -> TextureStripper:
    """A stripper whose downloads all succeed, with map 5 known to be slot 1 of pack 111."""

    class _Scraper:
        texpack_subasset_lookup = {5: ((111, 1),)}

        @staticmethod
        def get_roblosecurity(*, wait: bool = False) -> None:
            del wait

    downloaded: set[str] = set()

    def download(_url: str, dest: Path, _label: str) -> bool:
        downloaded.add(str(dest))
        return True

    def name(path: str, map_index: int | None = None) -> str:
        del map_index
        return 'downloaded.png' if path in downloaded else path

    monkeypatch.setattr(textures, 'convert_texpack_local', name)
    monkeypatch.setattr(
        'fleasion.proxy.addons.texture_stripper.router.download_remote_file', download
    )
    stripper = _stripper(maps)
    stripper.set_cache_scraper(cast('CacheScraperLike', _Scraper()))
    monkeypatch.setattr(stripper.precheck, 'local_copy', _local_copy)
    monkeypatch.setattr(stripper.precheck, 'needs_check', _needs_no_check)
    return stripper


def _check_old_slot_url(
    stripper: TextureStripper, maps: ReplacementMaps, location: str, served: str
) -> None:
    assert _served(stripper, location) == served

    ids, removals, cdn, local = maps
    use_replacements(stripper, (ids, removals, cdn, {**local, 999: 'other.png'}))

    assert _served(stripper, location) == served
    assert not stripper.has_pending()
    assert not stripper.routes.batch_generations


def test_an_old_slot_url_ends_with_its_rule() -> None:
    stripper = _stripper(_maps(local={'111:0': 'slot.png'}))
    _, locations = _batch(stripper, _pack(111))
    use_replacements(stripper, _maps(local={999: 'other.png'}))
    assert _served(stripper, locations[0]) is None


#
# Repeat requests
#


@pytest.mark.parametrize('durable', [True, False])
def test_a_solidmodel_is_replaced_for_as_long_as_routes_last(
    durable: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def inject(_body: bytes, path: Path, *, prefer_v3: bool) -> bytes:
        return f'{path.name} {prefer_v3}'.encode()

    monkeypatch.setattr(meshes, 'inject_obj_into_solidmodel', inject)
    stripper = _stripper(_maps(local={1: 'model.obj', 2: 'model.obj'}), durable=durable)
    entries: list[dict[str, object]] = [
        {'assetId': asset_id, 'assetType': 'SolidModel', 'requestId': str(asset_id)}
        for asset_id in (1, 2)
    ]
    _batch(stripper, entries)

    served: list[bytes | None] = []
    for _ in range(2):
        match = cdn_route(stripper, _CDN, '/1')
        served.append(
            stripper.process_solidmodel_response(
                b'original', cast('str', match[1]), f'https://{_CDN}/1', match[0] == 'solid_v3'
            )
            if match is not None
            else None
        )

    assert served == [b'model.obj True', b'model.obj True' if durable else None]
    assert cdn_route(stripper, _CDN, '/2') is not None


#
# Animations of one rig
#


def _animation_route(stripper: TextureStripper, asset_id: int = 1) -> object:
    entry: dict[str, object] = {
        'assetId': asset_id, 'assetType': 'Animation', 'assetTypeId': 24, 'requestId': 'a'
    }  # fmt: skip
    outbound, _ = _batch(stripper, [entry])
    assert outbound == [entry]
    return cdn_route(stripper, _CDN, '/a')


def _downloads(stripper: TextureStripper, monkeypatch: pytest.MonkeyPatch) -> None:
    """Have ID and URL targets resolve to files named after them."""

    def download(url: str, _dest: Path, _label: str) -> bool:
        return url.startswith('https://example.com/')

    monkeypatch.setattr(stripper.precheck, 'local_copy', _local_copy)
    monkeypatch.setattr(
        'fleasion.proxy.addons.texture_stripper.router.download_remote_file', download
    )


def test_rig_rules_apply_to_their_rig(monkeypatch: pytest.MonkeyPatch) -> None:
    maps = _maps(
        ids={'R15Animation': 77},
        local={'R6Animation': 'r6.rbxm', 'NonPlayerAnimation': 'r6.rbxm', 'Animation': 'any.rbxm'},
    )
    stripper = _stripper(maps)
    _downloads(stripper, monkeypatch)

    # The most specific rules come first, and a rule for every animation takes the rest
    assert _animation_route(stripper) == (
        'anim_rig',
        (
            AnimCandidate('r6.rbxm', frozenset({Rig.R6})),
            AnimCandidate('77.dat', frozenset({Rig.R15})),
            AnimCandidate('r6.rbxm', frozenset({Rig.UNKNOWN})),
            AnimCandidate('any.rbxm'),
        ),
    )


def test_rig_rules_that_remove_or_have_a_filter_apply_too() -> None:
    large = ReplacementFilter(min_kb=5)
    rules = StaticReplacements(
        _maps(removals={'R6Animation', 24}, local={'R15Animation': 'r15.rbxm'}),
        {'R15Animation': (FilteredRoute(large, ReplacementMode.LOCAL, 'large.rbxm'),)},
    )
    r15 = frozenset({Rig.R15})
    assert _animation_route(TextureStripper(rules)) == (
        'anim_rig',
        (
            AnimCandidate(None, frozenset({Rig.R6})),
            AnimCandidate('large.rbxm', r15, large),
            AnimCandidate('r15.rbxm', r15),
            AnimCandidate(None),
        ),
    )


def test_an_exact_removal_beats_rig_rules() -> None:
    stripper = _stripper(_maps(removals={1}, local={'R6Animation': 'r6.rbxm'}))
    entries: list[dict[str, object]] = [
        {'assetId': asset_id, 'assetType': 'Animation', 'requestId': str(asset_id)}
        for asset_id in (1, 2)
    ]
    sent, _ = stripper.process_batch_request(json.dumps(entries).encode(), {}, 'batch')
    assert json.loads(sent) == entries[1:]


def test_a_batch_resolves_the_target_of_a_rig_rule_once(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []
    stripper = _stripper(_maps(ids={'R6Animation': 77}))
    monkeypatch.setattr(stripper.precheck, 'local_copy', asked.append)
    entries: list[dict[str, object]] = [
        {'assetId': asset_id, 'assetType': 'Animation', 'requestId': str(asset_id)}
        for asset_id in range(1, 5)
    ]
    _batch(stripper, entries)
    assert asked == [77]


@pytest.mark.parametrize(
    ('key', 'entry'),
    [
        ('R6Animation', {'assetId': 1, 'assetType': 'Animation', 'requestId': 'a'}),
        ('111:0', _pack(111)[0]),
    ],
    ids=['rig', 'slot'],
)
def test_a_target_that_cannot_be_downloaded_is_left_alone_for_a_while(
    key: str, entry: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Scraper:
        texpack_subasset_lookup: dict[int, tuple[tuple[int, int], ...]] = {}
        asked = 0

        @staticmethod
        def get_roblosecurity(*, wait: bool = False) -> None:
            del wait

        def fetch_asset_with_place_id_retry(self, _id: str, **_kwargs: object) -> tuple[None, int]:
            self.asked += 1
            return None, 404

    scraper = _Scraper()
    stripper = _stripper(_maps(ids={key: 777777}))
    stripper.set_cache_scraper(cast('CacheScraperLike', scraper))
    monkeypatch.setattr(stripper.precheck, 'needs_check', _needs_no_check)

    for _ in range(2):
        _batch(stripper, [entry])
    assert scraper.asked == 1

    stripper.precheck.retry_after.clear()
    _batch(stripper, [entry])
    assert scraper.asked == 2


def test_an_exact_animation_rule_beats_rig_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    stripper = _stripper(_maps(local={1: 'exact.rbxm', 'R6Animation': 'r6.rbxm'}))
    _downloads(stripper, monkeypatch)
    assert _animation_route(stripper) == ('anim_rig', (AnimCandidate('exact.rbxm'),))
    r6 = AnimCandidate('r6.rbxm', frozenset({Rig.R6}))
    assert _animation_route(stripper, 2) == ('anim_rig', (r6,))


def test_a_rig_rule_without_its_file_leaves_animations_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_copy(_asset_id: int) -> None:
        return None

    stripper = _stripper(_maps(ids={'R6Animation': 77}))
    monkeypatch.setattr(stripper.precheck, 'local_copy', no_copy)
    assert _animation_route(stripper) is None


@pytest.mark.parametrize(
    ('original', 'served'),
    [(Rig.R6, b'for R6'), (Rig.R15, b'for R15'), (Rig.UNKNOWN, b'original')],
)
def test_the_candidate_for_the_originals_rig_is_served(
    original: Rig, served: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidates: list[AnimCandidate] = []
    for rig in (Rig.R6, Rig.R15):
        path = tmp_path / f'{rig}.rbxm'
        path.write_bytes(f'for {rig}'.encode())
        candidates.append(AnimCandidate(str(path), frozenset({rig})))

    def detect(source: bytes | Path, **_kwargs: object) -> Rig:
        if isinstance(source, bytes):
            return original
        return next(rig for path, rigs, _ in candidates for rig in rigs if path == str(source))

    monkeypatch.setattr(animation, 'detect_rig', detect)

    class _Context:
        class proxy:  # noqa: N801
            texture_stripper = _stripper(_maps())

    feature = CdnReplacements(cast('object', _Context()))  # pyright: ignore[reportArgumentType]
    match = cast(
        'Callable[[bytes, object], bytes]', feature.__getattribute__('_rig_matched_animation')
    )

    assert match(b'original', tuple(candidates)) == served

    # A replacement that can't be read, here a folder, keeps the original too
    folder = str(tmp_path)
    candidates[:] = [AnimCandidate(folder, frozenset({original}))]
    assert match(b'original', tuple(candidates)) == b'original'


def test_an_unavailable_animation_only_gets_a_rule_for_any_rig() -> None:
    entry = b'[{"assetId": 1, "assetType": "Animation", "assetTypeId": 24, "requestId": "a"}]'
    error = b'[{"requestId": "a", "errors": [{"code": 403, "message": "no"}]}]'
    stripper = _stripper(_maps(local={'R6Animation': 'r6.rbxm'}))
    stripper.process_batch_request(entry, {}, 'rig')
    assert stripper.process_batch_response(entry, error, {}, 'rig') is None

    use_replacements(stripper, _maps(local={'R6Animation': 'r6.rbxm', 24: 'any.rbxm'}))
    stripper.process_batch_request(entry, {}, 'any')
    rewritten = stripper.process_batch_response(entry, error, {}, 'any')
    assert rewritten is not None
    assert _served(stripper, json.loads(rewritten)[0]['location']) == 'any.rbxm'
