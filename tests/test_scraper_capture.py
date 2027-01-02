"""The scraper keeps complete originals, and only counts an asset as cached once it is saved."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from fleasion.cache import cache_manager as cache_module
from fleasion.cache.cache_manager import CacheManager
from fleasion.proxy.addons.cache_scraper import CacheScraper
from fleasion.proxy.addons.texture_stripper import TextureStripper
from fleasion.proxy.server import FleasionProxy
from libfleasion import texture
from tests.proxy_fakes import StaticReplacements, loopback_exchange

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

_CDN = 'fts.rbxcdn.com'
_MESH = b'version 2.00\nmesh'
_URL = f'https://{_CDN}/shared'


@pytest.fixture
def scraper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[CacheScraper]:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')
    manager = CacheManager()
    result = CacheScraper(manager)
    manager.set_scraper(result)
    result.enabled = True
    yield result
    _executor(result).shutdown(wait=True)
    timer = cast('threading.Timer | None', manager.__dict__['_index_commit_timer'])
    if timer is not None:
        timer.cancel()


def _pack(color: int) -> bytes:
    version = '<texturepack_version>2</texturepack_version>'
    return f'<roblox>{version}<color>{color}</color></roblox>'.encode()


def _executor(scraper: CacheScraper) -> ThreadPoolExecutor:
    return cast('ThreadPoolExecutor', scraper.__dict__['_executor'])


def _settle(scraper: CacheScraper) -> None:
    """Wait for the background work queued so far, and for the work it queues."""
    for _ in range(4):
        blocked = threading.Barrier(5)
        for _worker in range(4):
            _executor(scraper).submit(blocked.wait, 10)
        blocked.wait(10)


def _batch(
    scraper: CacheScraper, *assets: tuple[int, int], url: str = _URL
) -> None:
    """Announce assets, as IDs and types, that all download from one URL."""
    scraper.process_batch_response(
        json.dumps([{'assetId': asset_id} for asset_id, _type in assets]).encode(),
        json.dumps([{'location': url, 'assetTypeId': type_} for _id, type_ in assets]).encode(),
    )


def _download(scraper: CacheScraper, body: bytes = _MESH, url: str = _URL) -> None:
    scraper.process_cdn_response(url, url.removeprefix(f'https://{_CDN}'), body, 'x')


#
# What counts as an original
#


def _cdn_response(scraper: CacheScraper, response: bytes) -> bytes:
    """Fetch the shared URL through a real session that Roblox answers with these bytes."""

    async def run() -> bytes:
        proxy = FleasionProxy(
            texture_stripper=TextureStripper(StaticReplacements(({}, set(), {}, {}))),
            cache_scraper=scraper,
            host_certs={},
            tls_splice=True,
            intercept_hosts={_CDN},
        )

        request = f'GET /shared HTTP/1.1\r\nHost: {_CDN}\r\nConnection: close\r\n\r\n'.encode()
        return await loopback_exchange(proxy, _CDN, request, response)

    return asyncio.run(run())


def _http(status: str, body: bytes, *headers: str) -> bytes:
    lines = [f'HTTP/1.1 {status}', f'Content-Length: {len(body)}', *headers, 'Connection: close']
    return '\r\n'.join(lines).encode() + b'\r\n\r\n' + body


@pytest.mark.parametrize(
    'response',
    [
        _http('403 Forbidden', b'<Error>AccessDenied</Error>'),
        _http('404 Not Found', b'<Error>NoSuchKey</Error>'),
        _http('503 Service Unavailable', b'try again'),
        _http('206 Partial Content', _MESH[:6], f'Content-Range: bytes 0-5/{len(_MESH)}'),
        _http('206 Partial Content', _MESH[6:], f'Content-Range: bytes 6-16/{len(_MESH)}'),
        _http('206 Partial Content', _MESH[:6], 'Content-Range: bytes 0-5/*'),
        _http('206 Partial Content', _MESH[:6]),
    ],
    ids=['403', '404', '503', 'first part', 'last part', 'unknown total', 'no range'],
)
def test_an_incomplete_download_is_not_kept(scraper: CacheScraper, response: bytes) -> None:
    _batch(scraper, (1, 4))
    assert _cdn_response(scraper, response).startswith(response.split(b'\r\n')[0])
    _settle(scraper)
    assert scraper.cache_manager.get_asset('1', 4) is None

    # The whole file is still captured when the game asks again
    _cdn_response(scraper, _http('200 OK', _MESH))
    _settle(scraper)
    assert scraper.cache_manager.get_asset('1', 4) == _MESH


def test_a_range_covering_the_whole_file_is_kept(scraper: CacheScraper) -> None:
    _batch(scraper, (1, 4))
    whole = f'Content-Range: bytes 0-{len(_MESH) - 1}/{len(_MESH)}'
    _cdn_response(scraper, _http('206 Partial Content', _MESH, whole))
    _settle(scraper)
    assert scraper.cache_manager.get_asset('1', 4) == _MESH


#
# Assets sharing one download
#


def test_a_late_duplicate_waits_for_the_original_to_be_saved(
    scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    saving, finish = threading.Event(), threading.Event()
    store = scraper.cache_manager.store_asset

    def slow_store(asset_id: str, *args: object, **kwargs: object) -> bool:
        if asset_id == '1':
            saving.set()
            assert finish.wait(10)
        return cast('Callable[..., bool]', store)(asset_id, *args, **kwargs)

    monkeypatch.setattr(scraper.cache_manager, 'store_asset', slow_store)
    _batch(scraper, (1, 4))
    _download(scraper)
    assert saving.wait(10)

    # The game does not download the URL again for these
    _batch(scraper, (2, 4))
    _batch(scraper, (3, 4))
    threading.Timer(0.1, finish.set).start()
    _settle(scraper)

    assert {asset_id: scraper.cache_manager.get_asset(asset_id, 4) for asset_id in '123'} == {
        '1': _MESH,
        '2': _MESH,
        '3': _MESH,
    }


def test_a_duplicate_of_another_type_is_copied(scraper: CacheScraper) -> None:
    _batch(scraper, (1, 40))
    _download(scraper)
    _settle(scraper)

    _batch(scraper, (2, 4))
    _settle(scraper)

    assert scraper.cache_manager.get_asset('2', 4) == _MESH


def test_a_failed_save_leaves_every_duplicate_to_be_captured_again(
    scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> bool:
        return False

    with monkeypatch.context() as patched:
        patched.setattr(scraper.cache_manager, 'store_asset', refuse)
        _batch(scraper, (1, 4))
        _download(scraper)
        _batch(scraper, (2, 4))
        _settle(scraper)

    _download(scraper)
    _settle(scraper)
    assert scraper.cache_manager.get_asset('1', 4) == _MESH
    assert scraper.cache_manager.get_asset('2', 4) == _MESH


@pytest.mark.parametrize('converted_by', ['Fleasion', 'Roblox', 'nobody'])
def test_a_texture_that_could_not_be_saved_is_captured_again(
    converted_by: str, scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    ktx = b'\xabKTX 11\xbb\r\n\x1a\n' + bytes(80)
    png = b'\x89PNG\r\n\x1a\n' + bytes(20)

    def convert(_ktx: bytes) -> bytes:
        if converted_by == 'Fleasion':
            return png
        msg = 'unsupported'
        raise texture.TextureError(msg)

    def fetch(_asset_id: str) -> bytes | None:
        return png if converted_by == 'Roblox' else None

    def refuse(*_args: object, **_kwargs: object) -> bool:
        return False

    monkeypatch.setattr(texture, 'ktx_to_png', convert)
    monkeypatch.setattr(scraper, '_fetch_from_api', fetch)
    _batch(scraper, (1, 1))
    with monkeypatch.context() as patched:
        patched.setattr(scraper.cache_manager, 'store_asset', refuse)
        _download(scraper, ktx)
        _settle(scraper)
    assert scraper.cache_manager.get_asset('1', 1) is None

    _download(scraper, ktx)
    _settle(scraper)
    assert scraper.cache_manager.get_asset('1', 1) == (ktx if converted_by == 'nobody' else png)


def test_a_cleared_cache_forgets_the_duplicates_that_were_waiting(
    scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    saving, finish = threading.Event(), threading.Event()
    store = scraper.cache_manager.store_asset

    def slow_store(*args: object, **kwargs: object) -> bool:
        saving.set()
        assert finish.wait(10)
        return cast('Callable[..., bool]', store)(*args, **kwargs)

    # The first asset is still being saved when the cache is cleared
    with monkeypatch.context() as patched:
        patched.setattr(scraper.cache_manager, 'store_asset', slow_store)
        _batch(scraper, (1, 4))
        _download(scraper)
        assert saving.wait(10)
        _batch(scraper, (2, 4))
        old_executor = _executor(scraper)
        threading.Timer(0.1, finish.set).start()
        scraper.reset_for_cache_clear()
        old_executor.shutdown(wait=True)

    # Saving it again must not bring back the copy that waited for it
    _batch(scraper, (1, 4))
    _download(scraper)
    _settle(scraper)
    assert scraper.cache_manager.get_asset('1', 4) == _MESH
    assert scraper.cache_manager.get_asset('2', 4) is None


def test_a_duplicate_texture_pack_gets_its_own_manifest(
    scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    def manifest(asset_id: str) -> bytes:
        return _pack(int(asset_id) * 10)

    monkeypatch.setattr(scraper, '_fetch_from_api', manifest)
    _batch(scraper, (1, 63))
    _download(scraper, b'\xabKTX 20\xbb\r\n\x1a\n' + bytes(80))
    _settle(scraper)
    _batch(scraper, (2, 63))
    _settle(scraper)

    assert scraper.cache_manager.get_asset('1', 63) == manifest('1')
    assert scraper.cache_manager.get_asset('2', 63) == manifest('2')


#
# Deleted assets
#


@pytest.mark.parametrize('as_text', [False, True])
def test_a_deleted_asset_is_captured_again(scraper: CacheScraper, as_text: bool) -> None:
    if as_text:
        scraper.process_batch_response(
            json.dumps([{'assetId': '1'}]).encode(),
            json.dumps([{'location': _URL, 'assetTypeId': 4}]).encode(),
        )
    else:
        _batch(scraper, (1, 4))
    _download(scraper)
    _settle(scraper)
    assert scraper.cache_manager.delete_assets_batch([('1', 4)]) == (1, 0)

    _download(scraper)
    _settle(scraper)

    assert scraper.cache_manager.get_asset('1', 4) == _MESH


#
# Creators' places
#


@pytest.fixture
def creator_places(scraper: CacheScraper) -> Iterator[Callable[[int, int], list[int]]]:
    caches = [
        cast('dict[object, object]', vars(CacheScraper)[name])
        for name in ('_creator_place_cache', '_creator_last_success')
    ]
    for cache in caches:
        cache.clear()
    yield cast(
        'Callable[[int, int], list[int]]',
        scraper.__getattribute__('_fetch_place_ids_for_creator'),
    )
    for cache in caches:
        cache.clear()


def _games(*places: int) -> bytes:
    return json.dumps({'data': [{'rootPlace': {'id': place}} for place in places]}).encode()


def test_a_user_and_a_group_with_one_id_have_their_own_places(
    scraper: CacheScraper,
    creator_places: Callable[[int, int], list[int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get(_host: str, path: str, **kwargs: object) -> object:
        body = _games(1 if '/users/' in path else 2)
        return (body, 200) if kwargs.get('return_status') else body

    monkeypatch.setattr(scraper, '_https_get', get)

    assert creator_places(7, 1) == [1]
    assert creator_places(7, 2) == [2]


@pytest.mark.usefixtures('creator_places')
def test_the_place_that_worked_last_is_tried_first_for_its_creator_only(
    scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    creator = (7, 1)
    tried: list[str] = []

    def get(_host: str, _path: str, **kwargs: object) -> tuple[bytes | None, int]:
        headers = cast('dict[str, str] | None', kwargs.get('extra_headers')) or {}
        place = headers.get('Roblox-Place-Id')
        if place is None:
            return None, 403
        tried.append(place)
        return (b'asset', 200) if place == '3' else (None, 403)

    def creator_of(_asset_id: str) -> tuple[int, int]:
        return creator

    def places(_creator_id: int, _creator_type: int) -> list[int]:
        return [1, 2, 3]

    monkeypatch.setattr(scraper, '_https_get', get)
    monkeypatch.setattr(scraper, '_fetch_creator_info', creator_of)
    monkeypatch.setattr(scraper, '_fetch_place_ids_for_creator', places)

    for expected in (['1', '2', '3'], ['3']):
        assert scraper.fetch_asset_with_place_id_retry('1') == (b'asset', 200)
        assert tried == expected
        tried.clear()

    # A group with the same ID has its own places
    creator = (7, 2)
    assert scraper.fetch_asset_with_place_id_retry('1') == (b'asset', 200)
    assert tried == ['1', '2', '3']


@pytest.mark.parametrize('status', [None, 429, 503])
def test_a_failed_place_lookup_is_tried_again(
    status: int | None,
    scraper: CacheScraper,
    creator_places: Callable[[int, int], list[int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    online = False

    def get(_host: str, _path: str, **kwargs: object) -> object:
        body, found = (_games(5), 200) if online else (None, status)
        return (body, found) if kwargs.get('return_status') else body

    monkeypatch.setattr(scraper, '_https_get', get)

    assert creator_places(7, 1) == []
    online = True
    assert creator_places(7, 1) == [5]


def test_a_creator_without_places_is_remembered(
    scraper: CacheScraper,
    creator_places: Callable[[int, int], list[int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[str] = []

    def get(_host: str, path: str, **kwargs: object) -> object:
        requests.append(path)
        return (_games(), 200) if kwargs.get('return_status') else _games()

    monkeypatch.setattr(scraper, '_https_get', get)

    assert creator_places(7, 1) == []
    asked = len(requests)
    assert creator_places(7, 1) == []
    assert len(requests) == asked


#
# Maps of texture packs
#


def test_a_map_shared_by_two_packs_belongs_to_both(scraper: CacheScraper) -> None:
    populate = cast(
        'Callable[[int, bytes], None]',
        scraper.__getattribute__('_populate_texpack_subasset_lookup'),
    )
    for pack in (10, 20):
        populate(pack, _pack(5))
    populate(10, _pack(5))

    assert scraper.texpack_subasset_lookup[5] == ((10, 0), (20, 0))


#
# Streamed texture resolution upgrades
#


def _solid_ktx2(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    """An uncompressed RGBA8 KTX2 image of one colour, decodable locally by libfleasion."""
    image = texture.RgbaImage(width, height, bytes(rgba) * (width * height))
    return image.to_ktx2()


def _texpack_batch(scraper: CacheScraper, pack_id: int, slot: int, url: str) -> None:
    """Announce one TexturePack slot entry for ``pack_id`` at ``url``."""
    scraper.process_batch_response(
        json.dumps([{'assetId': pack_id, 'requestedBuildType': slot}]).encode(),
        json.dumps([{'location': url, 'assetTypeId': 63}]).encode(),
    )


def test_a_streamed_image_upgrades_when_higher_resolution_mip_packs_arrive(
    scraper: CacheScraper,
) -> None:
    low_url = f'https://{_CDN}/low-pack0'
    mid_url = f'https://{_CDN}/mid-pack1'
    high_url = f'https://{_CDN}/high-pack3'

    _batch(scraper, (101, 1), url=low_url)
    _download(scraper, _solid_ktx2(32, 32, (255, 0, 0, 255)), url=low_url)
    _settle(scraper)

    stored_low = scraper.cache_manager.get_asset('101', 1)
    assert stored_low is not None
    decoded_low = texture.decode_image(stored_low)
    assert (decoded_low.width, decoded_low.height) == (32, 32)

    # Persist resolved metadata to confirm upgrades keep it in index.json
    entry = cast('dict[str, object]', scraper.cache_manager.index['assets']['1_101'])
    entry['resolved_name'] = 'SwordTrail'
    entry['resolved_creator_name'] = 'Creator'

    _batch(scraper, (101, 1), url=mid_url)
    _download(scraper, _solid_ktx2(64, 64, (0, 255, 0, 255)), url=mid_url)
    _settle(scraper)

    stored_mid = scraper.cache_manager.get_asset('101', 1)
    assert stored_mid is not None
    decoded_mid = texture.decode_image(stored_mid)
    assert (decoded_mid.width, decoded_mid.height) == (64, 64)

    _batch(scraper, (101, 1), url=high_url)
    _download(scraper, _solid_ktx2(128, 128, (0, 0, 255, 255)), url=high_url)
    _settle(scraper)

    stored_high = scraper.cache_manager.get_asset('101', 1)
    assert stored_high is not None
    decoded_high = texture.decode_image(stored_high)
    assert (decoded_high.width, decoded_high.height) == (128, 128)
    upgraded_entry = cast('dict[str, object]', scraper.cache_manager.index['assets']['1_101'])
    assert upgraded_entry.get('resolved_name') == 'SwordTrail'
    assert upgraded_entry.get('resolved_creator_name') == 'Creator'


def test_a_lower_resolution_mip_pack_never_downgrades_a_cached_image(
    scraper: CacheScraper,
) -> None:
    high_url = f'https://{_CDN}/already-high'
    low_url = f'https://{_CDN}/late-low'

    _batch(scraper, (202, 1), url=high_url)
    _download(scraper, _solid_ktx2(128, 128, (10, 20, 30, 255)), url=high_url)
    _settle(scraper)

    # Lower-resolution download in the same session must be ignored
    _batch(scraper, (202, 1), url=low_url)
    _download(scraper, _solid_ktx2(32, 32, (200, 100, 50, 255)), url=low_url)
    _settle(scraper)
    first = scraper.cache_manager.get_asset('202', 1)
    assert first is not None
    assert (texture.decode_image(first).width, texture.decode_image(first).height) == (128, 128)

    # Lower-resolution download after tracking clears (or on restart) must also keep 128x128
    scraper.clear_tracking()
    _batch(scraper, (202, 1), url=low_url)
    _download(scraper, _solid_ktx2(32, 32, (200, 100, 50, 255)), url=low_url)
    _settle(scraper)
    second = scraper.cache_manager.get_asset('202', 1)
    assert second is not None
    assert (texture.decode_image(second).width, texture.decode_image(second).height) == (128, 128)


def test_a_cached_sibling_upgrades_a_lower_resolution_image(scraper: CacheScraper) -> None:
    low_url = f'https://{_CDN}/sib-low'
    high_url = f'https://{_CDN}/sib-high'

    _batch(scraper, (301, 1), (302, 1), url=low_url)
    _download(scraper, _solid_ktx2(32, 32, (255, 0, 0, 255)), url=low_url)
    _settle(scraper)

    # Asset 301 upgrades on the higher-resolution URL first
    _batch(scraper, (301, 1), url=high_url)
    _download(scraper, _solid_ktx2(128, 128, (0, 255, 0, 255)), url=high_url)
    _settle(scraper)

    # Asset 302 later maps to the same high-res URL; Roblox won't re-fetch it
    _batch(scraper, (302, 1), url=high_url)
    _settle(scraper)

    upgraded = scraper.cache_manager.get_asset('302', 1)
    assert upgraded is not None
    decoded = texture.decode_image(upgraded)
    assert (decoded.width, decoded.height) == (128, 128)


def test_a_private_texture_pack_fallback_upgrades_with_canonical_slot_zero(
    scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_api(_asset_id: str) -> None:
        return None

    monkeypatch.setattr(scraper, '_fetch_from_api', no_api)
    low_url = f'https://{_CDN}/tp-slot0-low'
    high_url = f'https://{_CDN}/tp-slot0-high'
    normal_url = f'https://{_CDN}/tp-slot1-high'

    _texpack_batch(scraper, 401, 0, low_url)
    _download(scraper, _solid_ktx2(32, 32, (255, 0, 0, 255)), url=low_url)
    _settle(scraper)

    initial = scraper.cache_manager.get_asset('401', 63)
    assert initial is not None
    assert texture.Ktx2Info.read(initial).width == 32

    # Slot 1 (Normal) at higher resolution must not replace the Color fallback in .bin
    _texpack_batch(scraper, 401, 1, normal_url)
    _download(scraper, _solid_ktx2(256, 256, (128, 128, 255, 255)), url=normal_url)
    _settle(scraper)
    still_low = scraper.cache_manager.get_asset('401', 63)
    assert still_low is not None
    assert texture.Ktx2Info.read(still_low).width == 32

    # Slot 0 (Color) upgrade promotes TexturePack/401.bin to 128x128
    _texpack_batch(scraper, 401, 0, high_url)
    _download(scraper, _solid_ktx2(128, 128, (0, 255, 0, 255)), url=high_url)
    _settle(scraper)

    upgraded = scraper.cache_manager.get_asset('401', 63)
    assert upgraded is not None
    assert texture.Ktx2Info.read(upgraded).width == 128


def test_a_public_texture_pack_manifest_stays_xml_while_raw_sidecar_upgrades(
    scraper: CacheScraper, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _pack(999)

    def fetch_manifest(_asset_id: str) -> bytes:
        return manifest

    monkeypatch.setattr(scraper, '_fetch_from_api', fetch_manifest)
    low_url = f'https://{_CDN}/tp-pub-low'
    high_url = f'https://{_CDN}/tp-pub-high'

    _texpack_batch(scraper, 402, 0, low_url)
    _download(scraper, _solid_ktx2(32, 32, (255, 0, 0, 255)), url=low_url)
    _settle(scraper)

    assert scraper.cache_manager.get_asset('402', 63) == manifest
    raw_low = scraper.cache_manager.get_raw_asset('402', 63)
    assert raw_low is not None
    assert texture.Ktx2Info.read(raw_low).width == 32

    _texpack_batch(scraper, 402, 0, high_url)
    _download(scraper, _solid_ktx2(128, 128, (0, 255, 0, 255)), url=high_url)
    _settle(scraper)

    assert scraper.cache_manager.get_asset('402', 63) == manifest
    raw_high = scraper.cache_manager.get_raw_asset('402', 63)
    assert raw_high is not None
    assert texture.Ktx2Info.read(raw_high).width == 128
