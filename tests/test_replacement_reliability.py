"""Replacements survive cached redirects, direct endpoints, and removal retries."""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import socket
import ssl
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

import pytest

from fleasion.config.replacement_filters import FilteredRoute, ReplacementFilter
from fleasion.config.types import ProxyDebugMode, ReplacementMode
from fleasion.proxy.addons.cache_scraper import CacheScraper
from fleasion.proxy.addons.texture_stripper import (
    REMOVED_ASSET_ERROR,
    AnimCandidate,
    RouteAction,
    TextureStripper,
    is_synthetic_cdn_request,
    removals,
    routes,
    synthetic_cdn_path,
    textures,
)
from fleasion.proxy.options import RuntimeOptions
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.transport.upstream import UpstreamConnectResult
from fleasion.utils.security.certs import generate_ca, generate_host_cert, generate_multi_host_cert
from tests.proxy_fakes import RecordingWriter, attach_runtime, cdn_route, replacements_from

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.cache.cache_manager import CacheManager
    from fleasion.config.types import ReplacementMaps

_ASSET_HOST = 'assetdelivery.roblox.com'
_CDN_HOST = 'fts.rbxcdn.com'
_ORIGINAL = f'https://{_CDN_HOST}/original-hash?__token__=hidden'


class _Config:
    replacements_generation = 0

    def __init__(
        self,
        *,
        removals: set[int | str] | None = None,
        cdn: dict[int | str, str] | None = None,
        local: dict[int | str, str] | None = None,
    ) -> None:
        self.removals: set[int | str] = removals or set()
        self.cdn: dict[int | str, str] = cdn or {}
        self.local: dict[int | str, str] = local or {}

    def get_all_replacements(self) -> ReplacementMaps:
        return {}, self.removals, self.cdn, self.local


def _stripper(config: _Config) -> TextureStripper:
    return TextureStripper(replacements_from(config))


# Durable route defaults


def test_client_default_enables_durable_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('FLEASION_ASSET_SYNTHETIC_CDN', raising=False)
    stripper = _stripper(_Config())
    assert not stripper.synthetic_cdn_enabled
    stripper.set_synthetic_cdn_default(True)
    assert stripper.synthetic_cdn_enabled
    stripper.set_synthetic_cdn_default(False)
    assert not stripper.synthetic_cdn_enabled


@pytest.mark.parametrize(('value', 'expected'), [('0', False), ('1', True)])
def test_environment_override_beats_client_default(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: bool
) -> None:
    monkeypatch.setenv('FLEASION_ASSET_SYNTHETIC_CDN', value)
    stripper = _stripper(_Config())
    stripper.set_synthetic_cdn_default(not expected)
    assert stripper.synthetic_cdn_enabled is expected


# Stale synthetic paths


def test_stale_path_without_rule_falls_back_to_direct_endpoint() -> None:
    stripper = _stripper(_Config())
    path = synthetic_cdn_path(555, None, 3)
    assert is_synthetic_cdn_request(_CDN_HOST, path)
    expected = ('cdn', 'https://assetdelivery.roblox.com/v1/asset?id=555')
    assert cdn_route(stripper, _CDN_HOST, path) == expected
    assert cdn_route(stripper, _CDN_HOST, path) == expected


def test_stale_path_prefers_current_cdn_rule_and_type_rule(tmp_path: Path) -> None:
    sound = tmp_path / 'type.ogg'
    sound.write_bytes(b'OGG')
    config = _Config(cdn={555: 'https://example.net/a.ogg'}, local={3: str(sound)})
    stripper = _stripper(config)
    assert cdn_route(stripper, _CDN_HOST, synthetic_cdn_path(555, None, 3)) == (
        'cdn',
        'https://example.net/a.ogg',
    )
    assert cdn_route(stripper, _CDN_HOST, synthetic_cdn_path(777, None, 3)) == (
        'local',
        str(sound),
    )


def test_stale_legacy_token_stays_unresolved() -> None:
    stripper = _stripper(_Config())
    assert cdn_route(stripper, _CDN_HOST, '/__fleasion__/asset/' + '0' * 32) is None


# Direct asset endpoints


def test_direct_asset_action_matches_batch_specificity(tmp_path: Path) -> None:
    local = tmp_path / 'local.ogg'
    local.write_bytes(b'OGG')
    config = _Config(
        removals={1, 2, 3},
        cdn={2: 'https://example.net/two.ogg', 3: 'https://example.net/three.ogg'},
        local={3: str(local)},
    )
    stripper = _stripper(config)
    maps = config.get_all_replacements()
    assert stripper.direct_asset_action('/v1/asset?id=1', maps) == ('remove', '')
    assert stripper.direct_asset_action('/v1/asset?id=2', maps) == (
        'cdn',
        'https://example.net/two.ogg',
    )
    assert stripper.direct_asset_action('/v1/assetId/3', maps) == ('local', str(local))
    assert stripper.direct_asset_action('/v1/asset?id=4', maps) is None
    assert stripper.direct_asset_action('/v1/assets/batch', maps) is None


def test_direct_redirect_location_points_at_durable_route(tmp_path: Path) -> None:
    local = tmp_path / 'local.ogg'
    local.write_bytes(b'OGG')
    stripper = _stripper(_Config(local={9: str(local)}))
    location, body = stripper.rewrite_direct_asset_response(
        '/v1/asset?id=9', (RouteAction.LOCAL, str(local)), _ORIGINAL, b''
    )
    assert body is None
    assert location is not None
    assert 'hidden' not in location
    path = urlsplit(location).path
    for _ in range(3):
        assert cdn_route(stripper, _CDN_HOST, path) == ('local', str(local))


@pytest.mark.parametrize('plural', [False, True])
def test_direct_json_location_is_rewritten(plural: bool) -> None:
    destination = 'https://example.net/replacement.ogg'
    stripper = _stripper(_Config(cdn={9: destination}))
    item: dict[str, object] = {'requestId': 'x', 'assetTypeId': 3, 'IsHashDynamic': False}
    if plural:
        item['locations'] = [{'assetFormat': 'source', 'location': _ORIGINAL}]
    else:
        item['location'] = _ORIGINAL
    location, body = stripper.rewrite_direct_asset_response(
        '/v1/assetId/9', (RouteAction.CDN, destination), '', json.dumps(item).encode()
    )
    assert location is None
    assert body is not None
    rewritten = cast('dict[str, object]', json.loads(body))
    assert rewritten['assetTypeId'] == 3
    if plural:
        entries = cast('list[dict[str, str]]', rewritten['locations'])
        url = entries[0]['location']
        assert entries[0]['assetFormat'] == 'source'
    else:
        url = cast('str', rewritten['location'])
    assert cdn_route(stripper, _CDN_HOST, urlsplit(url).path) == ('cdn', destination)


def test_direct_response_without_location_is_untouched() -> None:
    stripper = _stripper(_Config(cdn={9: 'https://example.net/x'}))
    action = (RouteAction.CDN, 'https://example.net/x')
    assert stripper.rewrite_direct_asset_response('/v1/asset?id=9', action, '', b'') == (
        None,
        None,
    )
    assert stripper.rewrite_direct_asset_response(
        '/v1/assetId/9', action, '', b'{"errors":[{"code":404}]}'
    ) == (None, None)


class _Harness:
    """A live proxy whose assetdelivery upstream answers with one canned response."""

    def __init__(
        self,
        tmp_path: Path,
        stripper: TextureStripper,
        upstream: bytes,
        scraper: CacheScraper | None = None,
    ) -> None:
        self.ca, key = generate_ca(tmp_path)
        self.proxy = FleasionProxy(
            texture_stripper=stripper,
            cache_scraper=scraper or cast('CacheScraper', SimpleNamespace(enabled=False)),
            host_certs={_ASSET_HOST: generate_host_cert(_ASSET_HOST, self.ca, key, tmp_path)},
            default_cert=generate_multi_host_cert('harness', {_ASSET_HOST}, self.ca, key, tmp_path),
            upstream_endpoints={},
            explicit_proxy=True,
            port=0,
        )
        self.upstream = upstream
        self.upstream_writes: list[RecordingWriter] = []
        self.port = 0

    async def _connect(self, host: str, **_kwargs: object) -> UpstreamConnectResult:
        assert host == _ASSET_HOST
        reader = asyncio.StreamReader()
        reader.feed_data(self.upstream)
        reader.feed_eof()
        writer = RecordingWriter()
        self.upstream_writes.append(writer)
        return UpstreamConnectResult(
            reader=reader,
            writer=cast('asyncio.StreamWriter', writer),
            endpoint='stub',
            method='stub',
        )

    async def start(self) -> None:
        self.proxy.upstreams.__dict__['connect'] = self._connect
        await self.proxy.start()
        sockets = cast('list[socket.socket]', getattr(self.proxy.__dict__['_server'], 'sockets'))
        self.port = sockets[0].getsockname()[1]

    async def request(self, method: str, path: str, body: bytes = b'') -> bytes:
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write(
            f'CONNECT {_ASSET_HOST}:443 HTTP/1.1\r\nHost: {_ASSET_HOST}:443\r\n\r\n'.encode()
        )
        await writer.drain()
        assert (await reader.readuntil(b'\r\n\r\n')).startswith(b'HTTP/1.1 200 ')
        ctx = ssl.create_default_context(cafile=str(self.ca))
        await writer.start_tls(ctx, server_hostname=_ASSET_HOST)
        writer.write(
            f'{method} {path} HTTP/1.1\r\nHost: {_ASSET_HOST}\r\n'
            f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n'
            'Connection: close\r\n\r\n'.encode()
            + body
        )
        await writer.drain()
        response = await asyncio.wait_for(reader.read(), timeout=4)
        writer.close()
        await writer.wait_closed()
        return response


def _upstream_json(body: object) -> bytes:
    payload = json.dumps(body).encode()
    return (
        f'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
        f'Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n'.encode()
        + payload
    )


def test_proxy_removes_and_reroutes_direct_asset_requests(tmp_path: Path) -> None:
    destination = 'https://example.net/replacement.ogg'
    config = _Config(removals={77}, cdn={88: destination})
    stripper = _stripper(config)
    upstream = (
        f'HTTP/1.1 302 Found\r\nLocation: {_ORIGINAL}\r\n'
        'Content-Length: 0\r\nConnection: close\r\n\r\n'.encode()
    )
    harness = _Harness(tmp_path, stripper, upstream)

    async def run() -> None:
        await harness.start()
        try:
            # A removed asset is answered locally instead of reaching Roblox
            removed = await harness.request('GET', '/v1/asset?id=77')
            assert removed.startswith(b'HTTP/1.1 404')
            assert removed.endswith(
                b'{"errors":[{"code":404,"message":"Request asset was not found"}]}'
            )
            assert harness.upstream_writes == []

            # A CDN rule rewrites the redirect to a durable synthetic route
            rerouted = await harness.request('GET', '/v1/asset?id=88')
            assert rerouted.startswith(b'HTTP/1.1 302')
            assert len(harness.upstream_writes) == 1
            headers = rerouted.partition(b'\r\n\r\n')[0].decode().split('\r\n')
            location = next(
                line.partition(':')[2].strip()
                for line in headers
                if line.lower().startswith('location:')
            )
            assert 'hidden' not in location
            path = urlsplit(location).path
            assert is_synthetic_cdn_request(_CDN_HOST, path)
            for _ in range(2):
                assert cdn_route(stripper, _CDN_HOST, path) == ('cdn', destination)
        finally:
            await harness.proxy.stop()

    asyncio.run(run())


def _v3_entry(request_id: str, asset_id: int) -> dict[str, object]:
    return {
        'requestId': request_id,
        'asset': {'assetId': asset_id},
        'version': {'stable': {}},
        'assetType': 'Mesh',
    }


_V3_NOT_FOUND: dict[str, object] = {
    'code': 'ASSET_VERSION_NOT_FOUND',
    'message': 'Request asset was not found',
    'details': {'reason': 'ASSET_NOT_FOUND', 'additionalProperties': {}},
}


def test_proxy_answers_removed_v3_entries_in_v3_schema(tmp_path: Path) -> None:
    config = _Config(removals={10, 11})
    stripper = _stripper(config)
    upstream = _upstream_json(
        {
            'assets': [
                {'requestId': 'keep', 'assetId': 12, 'assetTypeId': 4, 'location': _ORIGINAL}
            ],
            'meta': 'kept',
        }
    )
    harness = _Harness(tmp_path, stripper, upstream)

    async def run() -> None:
        await harness.start()
        try:
            # Partly removed: the forwarded batch omits the removed entries
            body = json.dumps(
                {'assets': [_v3_entry('keep', 12), _v3_entry('arm', 10), _v3_entry('arm2', 11)]}
            ).encode()
            response = await harness.request('POST', '/v3/assets/batch', body)
            assert response.startswith(b'HTTP/1.1 200')
            sent = bytes(harness.upstream_writes[0].data).partition(b'\r\n\r\n')[2]
            assert [a['requestId'] for a in json.loads(sent)['assets']] == ['keep']
            data = cast('dict[str, object]', json.loads(response.partition(b'\r\n\r\n')[2]))
            assert data['meta'] == 'kept'
            assets = cast('list[dict[str, object]]', data['assets'])
            assert [a['requestId'] for a in assets] == ['keep', 'arm', 'arm2']
            assert assets[1] == {
                'requestId': 'arm',
                'assetId': 10,
                'assetTypeId': 0,
                'errors': [_V3_NOT_FOUND],
            }

            # Fully removed: answered locally without contacting Roblox
            body = json.dumps({'assets': [_v3_entry('arm', 10)]}).encode()
            response = await harness.request('POST', '/v3/assets/batch', body)
            assert response.startswith(b'HTTP/1.1 200')
            assert len(harness.upstream_writes) == 1
            data = cast('dict[str, object]', json.loads(response.partition(b'\r\n\r\n')[2]))
            assert data == {
                'assets': [
                    {
                        'requestId': 'arm',
                        'assetId': 10,
                        'assetTypeId': 0,
                        'errors': [_V3_NOT_FOUND],
                    }
                ]
            }
        finally:
            await harness.proxy.stop()

    asyncio.run(run())


def _prewarm_event(name: str, data: dict[str, object]) -> bytes:
    return f'event: {name}\ndata: {json.dumps(data)}\n\n'.encode()


def _upstream_prewarm(*asset_ids: int) -> tuple[bytes, bytes]:
    """Return a prewarm stream and the chunked, gzipped response carrying it."""
    stream = (
        _prewarm_event('bundle', {'target': {'place': {'placeId': 292439477}}})
        + b''.join(
            _prewarm_event(
                'asset',
                {'assetId': asset_id, 'assetTypeId': 4, 'location': f'https://{_CDN_HOST}/{asset_id}'},
            )
            for asset_id in asset_ids
        )
        + _prewarm_event('done', {'complete': True})
    )
    compressed = gzip.compress(stream)
    chunks = b''.join(
        f'{len(part):x}\r\n'.encode() + part + b'\r\n'
        for part in (compressed[:40], compressed[40:])
    )
    response = (
        b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\n'
        b'Content-Encoding: gzip\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n'
        + chunks
        + b'0\r\n\r\n'
    )
    return stream, response


def _http_body(response: bytes) -> tuple[str, bytes]:
    head, _, body = response.partition(b'\r\n\r\n')
    return head.decode().lower(), body


@pytest.mark.usefixtures('logged')
def test_proxy_holds_rule_targets_back_from_the_prewarm(tmp_path: Path) -> None:
    stream, upstream = _upstream_prewarm(1000010, 1000012)
    harness = _Harness(tmp_path, _stripper(_Config(removals={1000010})), upstream)
    request = json.dumps({'target': {'place': {'placeId': 292439477}}}).encode()

    async def run() -> None:
        await harness.start()
        try:
            response = await harness.request('POST', '/v3/assets/prewarm', request)
        finally:
            await harness.proxy.stop()
        head, body = _http_body(response)
        assert head.startswith('http/1.1 200')
        assert 'content-encoding' not in head
        assert 'text/event-stream' in head
        assert body == stream.replace(
            _prewarm_event(
                'asset', {'assetId': 1000010, 'assetTypeId': 4, 'location': f'https://{_CDN_HOST}/1000010'}
            ),
            b'',
        )

    asyncio.run(run())


def test_proxy_forwards_the_prewarm_untouched_without_rules(tmp_path: Path) -> None:
    _stream, upstream = _upstream_prewarm(1000010, 1000012)
    harness = _Harness(tmp_path, _stripper(_Config()), upstream)

    async def run() -> None:
        await harness.start()
        try:
            response = await harness.request('POST', '/v3/assets/prewarm', b'{}')
        finally:
            await harness.proxy.stop()
        head, body = _http_body(response)
        assert 'content-encoding: gzip' in head
        assert body == upstream.partition(b'\r\n\r\n')[2]

    asyncio.run(run())


@pytest.mark.usefixtures('logged')
def test_proxy_scrapes_the_prewarm_without_rules(tmp_path: Path) -> None:
    stream, upstream = _upstream_prewarm(1000010, 1000012)
    scraper = CacheScraper(cast('CacheManager', SimpleNamespace()))
    scraper.set_enabled(True)
    harness = _Harness(tmp_path, _stripper(_Config()), upstream, scraper)

    async def run() -> None:
        await harness.start()
        try:
            response = await harness.request('POST', '/v3/assets/prewarm', b'{}')
        finally:
            await harness.proxy.stop()

        # The client still gets the whole stream
        head, body = _http_body(response)
        assert 'content-encoding: gzip' in head
        assert 'transfer-encoding' not in head
        assert gzip.decompress(body) == stream

        assert scraper.cache_logs == {
            asset_id: {'location': f'https://{_CDN_HOST}/{asset_id}', 'assetTypeId': 4}
            for asset_id in (1000010, 1000012)
        }

    asyncio.run(run())


# Batch removals


@pytest.mark.usefixtures('logged')
def test_removed_batch_entries_receive_permanent_errors() -> None:
    config = _Config(removals={10, 11})
    stripper = _stripper(config)
    request = json.dumps(
        [
            {'requestId': 'keep', 'assetId': 12, 'assetType': 'Image'},
            {'requestId': 'arm-left', 'assetId': 10, 'assetType': 'Mesh'},
            {'requestId': 'arm-right', 'assetId': 11, 'assetType': 'Mesh'},
        ]
    ).encode()
    sent, _ = stripper.process_batch_request(
        request, {}, 'removal'
    )
    assert [item['requestId'] for item in json.loads(sent)] == ['keep']
    upstream = json.dumps([{'requestId': 'keep', 'location': _ORIGINAL}]).encode()
    response = stripper.process_batch_response(sent, upstream, {}, 'removal')
    assert response is not None
    items = cast('list[dict[str, object]]', json.loads(response))
    assert [item['requestId'] for item in items] == ['keep', 'arm-left', 'arm-right']
    assert items[1]['errors'] == [{**REMOVED_ASSET_ERROR, 'customErrorCode': 14}]
    assert items[1]['assetTypeId'] == 0
    assert stripper.take_removed_response_items('removal') == []


def test_discarded_batch_forgets_removed_entries() -> None:
    config = _Config(removals={10})
    stripper = _stripper(config)
    request = b'[{"requestId":"a","assetId":10},{"requestId":"b","assetId":12}]'
    stripper.process_batch_request(request, {}, 'failed')
    stripper.discard_batch('failed')
    assert stripper.take_removed_response_items('failed') == []


def _numbers(line: str) -> list[int]:
    return [int(value) for value in re.findall(r'\d+', line)]


def test_removal_logs_list_ids_once_then_summarize(
    monkeypatch: pytest.MonkeyPatch, logged: list[str]
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(removals.time, 'monotonic', lambda: clock[0])
    stripper = _stripper(_Config())
    stripper.removal_log.log(list(range(1, 11)))
    # The count, then at most eight IDs and how many were left out
    assert _numbers(logged[0]) == [10, 1, 2, 3, 4, 5, 6, 7, 8, 2]
    for _ in range(5):
        stripper.removal_log.log([1, 2, 3])
    assert len(logged) == 2
    assert _numbers(logged[1])[0] == 3

    # Further repeats wait for the next summary
    for _ in range(5):
        stripper.removal_log.log([1, 2, 3])
    assert len(logged) == 2
    clock[0] += 61
    stripper.removal_log.log([4, 99], unbatched=True)
    assert len(logged) == 4
    assert _numbers(logged[2]) == [1, 99]
    assert 'unbatched' in logged[2]
    assert _numbers(logged[3])[0] == 28


@pytest.mark.parametrize(
    ('debug', 'expected'),
    [
        (None, True),
        (ProxyDebugMode.CDN, True),
        (ProxyDebugMode.ASSET_DELIVERY, False),
    ],
)
def test_durable_routes_follow_cdn_interception(
    monkeypatch: pytest.MonkeyPatch, debug: ProxyDebugMode | None, expected: bool
) -> None:
    from fleasion.proxy.master import ProxyMaster

    monkeypatch.delenv('FLEASION_ASSET_SYNTHETIC_CDN', raising=False)
    master = attach_runtime(object.__new__(ProxyMaster))
    master.__dict__['runtime'] = RuntimeOptions(proxy_debug=debug)
    stripper = _stripper(_Config())
    master.__dict__['_texture_stripper'] = stripper
    master._apply_synthetic_cdn_default()  # pyright: ignore[reportPrivateUsage]
    assert stripper.synthetic_cdn_enabled is expected


# Original-URL routes that cannot use durable links


class _FilteredConfig(_Config):
    def __init__(self, filtered: dict[int | str, tuple[FilteredRoute, ...]]) -> None:
        super().__init__()
        self.filtered = filtered

    def get_filtered_replacements(self) -> dict[int | str, tuple[FilteredRoute, ...]]:
        return self.filtered


def _route_original(
    stripper: TextureStripper, config: _Config, entry: dict[str, object], response: object
) -> None:
    request = json.dumps([{'requestId': 'a', **entry}]).encode()
    sent, _ = stripper.process_batch_request(request, {}, 'b')
    stripper.process_batch_response(sent, json.dumps(response).encode(), {}, 'b')


@pytest.mark.parametrize('durable', [True, False])
def test_filtered_route_survives_repeat_requests_only_with_durable_routes(
    monkeypatch: pytest.MonkeyPatch, durable: bool
) -> None:
    monkeypatch.delenv('FLEASION_ASSET_SYNTHETIC_CDN', raising=False)
    short = FilteredRoute(ReplacementFilter(max_seconds=1), ReplacementMode.LOCAL, '/tmp/click.ogg')
    config = _FilteredConfig({3: (short,)})
    stripper = _stripper(config)
    stripper.set_synthetic_cdn_default(durable)
    _route_original(
        stripper,
        config,
        {'assetId': 1234, 'assetType': 'Audio'},
        [{'requestId': 'a', 'location': _ORIGINAL}],
    )
    assert cdn_route(stripper, _CDN_HOST, '/original-hash') == ('filtered', (short,))
    repeat = cdn_route(stripper, _CDN_HOST, '/original-hash')
    assert repeat == (('filtered', (short,)) if durable else None)


def test_rig_detected_animation_route_survives_repeat_requests(tmp_path: Path) -> None:
    animation = tmp_path / 'replacement.anim'
    animation.write_bytes(b'ANIM')
    config = _Config(local={111: str(animation)})
    stripper = _stripper(config)
    stripper.set_synthetic_cdn_default(True)
    _route_original(
        stripper,
        config,
        {'assetId': 111, 'assetType': 'Animation', 'assetTypeId': 24},
        [{'requestId': 'a', 'location': _ORIGINAL}],
    )
    for _ in range(3):
        assert cdn_route(stripper, _CDN_HOST, '/original-hash') == (
            'anim_rig',
            (AnimCandidate(str(animation)),),
        )


def test_multi_format_route_survives_repeat_requests(tmp_path: Path) -> None:
    texture = tmp_path / 'replacement.png'
    texture.write_bytes(b'PNG')
    config = _Config(local={111: str(texture)})
    stripper = _stripper(config)
    stripper.set_synthetic_cdn_default(True)
    locations = [
        {'assetFormat': 'source', 'location': _ORIGINAL},
        {'assetFormat': 'ktx2', 'location': f'https://{_CDN_HOST}/ktx2-hash'},
    ]
    _route_original(
        stripper,
        config,
        {'assetId': 111, 'assetType': 'Image'},
        [{'requestId': 'a', 'locations': locations}],
    )
    for _ in range(3):
        for path in ('/original-hash', '/ktx2-hash'):
            assert cdn_route(stripper, _CDN_HOST, path) == ('local', str(texture))


def test_sticky_original_routes_are_bounded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(routes, 'STICKY_ROUTE_LIMIT', 2)
    texture = tmp_path / 'replacement.png'
    texture.write_bytes(b'PNG')
    config = _Config(local={111: str(texture)})
    stripper = _stripper(config)
    stripper.set_synthetic_cdn_default(True)
    for index in range(4):
        locations = [
            {'assetFormat': 'source', 'location': f'https://{_CDN_HOST}/source-{index}'},
            {'assetFormat': 'ktx2', 'location': f'https://{_CDN_HOST}/ktx2-{index}'},
        ]
        _route_original(
            stripper,
            config,
            {'assetId': 111, 'assetType': 'Image'},
            [{'requestId': 'a', 'locations': locations}],
        )
    assert cdn_route(stripper, _CDN_HOST, '/source-0') is None
    assert cdn_route(stripper, _CDN_HOST, '/ktx2-3') == ('local', str(texture))


def test_kept_solidmodel_routes_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, 'STICKY_ROUTE_LIMIT', 2)
    config = _Config(local={111: 'model.obj'})
    stripper = _stripper(config)
    stripper.set_synthetic_cdn_default(True)
    for index in range(4):
        _route_original(
            stripper,
            config,
            {'assetId': 111, 'assetType': 'SolidModel'},
            [{'requestId': 'a', 'location': f'https://{_CDN_HOST}/{index}'}],
        )
    kept = [cdn_route(stripper, _CDN_HOST, f'/{index}') is not None for index in range(4)]
    assert kept == [False, False, True, True]
    assert len(stripper.routes.solid_force_v3) == 2


# TexturePack slots


def test_stale_texturepack_slot_is_rebuilt_from_current_rules(tmp_path: Path) -> None:
    texture = tmp_path / 'slot.png'
    texture.write_bytes(b'PNG')
    stripper = _stripper(_Config(local={'555:1': str(texture)}))
    expected = textures.convert_texpack_local(str(texture), map_index=1)
    assert cdn_route(stripper, _CDN_HOST, synthetic_cdn_path(555, 1, 63)) == (
        'local',
        expected,
    )

    # A slot the rules no longer cover has no original to fall back to
    assert cdn_route(stripper, _CDN_HOST, synthetic_cdn_path(555, 0, 63)) is None


def test_stale_texturepack_slot_prefers_local_over_cdn(tmp_path: Path) -> None:
    texture = tmp_path / 'slot.png'
    texture.write_bytes(b'PNG')
    config = _Config(
        cdn={'555:1': 'https://example.net/normal.png'},
        local={'555:1': str(texture)},
    )
    action = cdn_route(_stripper(config), _CDN_HOST, synthetic_cdn_path(555, 1, 63))
    assert action is not None
    assert action[0] == 'local'
