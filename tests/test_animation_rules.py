"""Animation rules that depend on the original, through a real session."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.config.replacement_filters import FilteredRoute, ReplacementFilter
from fleasion.config.types import ReplacementMode
from fleasion.proxy.addons.texture_stripper import TextureStripper
from fleasion.proxy.server import FleasionProxy
from libfleasion import animation
from libfleasion.animation import Rig
from tests.proxy_fakes import StaticReplacements, loopback_exchange

if TYPE_CHECKING:
    from fleasion.proxy.addons.cache_scraper import CacheScraper

_API = 'assetdelivery.roblox.com'
_CDN = 'fts.rbxcdn.com'
_LARGE_R15 = b'R15' + bytes(2048)


class _Scraper:
    """Records the originals it is given."""

    enabled = True
    texpack_subasset_lookup: dict[int, tuple[tuple[int, int], ...]] = {}

    def __init__(self) -> None:
        self.captured: list[bytes] = []

    def process_cdn_response(self, _url: str, _path: str, body: bytes, _type: str) -> None:
        self.captured.append(body)


@pytest.fixture(autouse=True)
def _rigs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read an original's rig from its first letters. Replacements are served as they are."""

    def detect(source: bytes | Path, **_kwargs: object) -> Rig:
        if isinstance(source, Path):
            return Rig.UNKNOWN
        named = (rig for rig in (Rig.R15, Rig.R6) if source.startswith(str(rig).encode()))
        return next(named, Rig.UNKNOWN)

    monkeypatch.setattr(animation, 'detect_rig', detect)


def _file(folder: Path, name: str) -> str:
    path = folder / f'{name}.rbxm'
    path.write_bytes(name.encode())
    return str(path)


def _rules(folder: Path) -> StaticReplacements:
    """Remove R6 animations, replace large R15 ones, and replace all others with another file."""
    large = FilteredRoute(
        ReplacementFilter(min_kb=1), ReplacementMode.LOCAL, _file(folder, 'large')
    )
    return StaticReplacements(
        ({}, {'R6Animation'}, {}, {'Animation': _file(folder, 'any')}),
        {'R15Animation': (large,)},
    )


def _fetch(replacements: StaticReplacements, response: bytes) -> tuple[bytes, bytes, list[bytes]]:
    """Fetch an announced animation, returning the response and what the scraper captured."""
    stripper = TextureStripper(replacements)
    entry = [{'assetId': 1, 'assetType': 'Animation', 'assetTypeId': 24, 'requestId': 'a'}]
    sent, _ = stripper.process_batch_request(json.dumps(entry).encode(), {}, 'batch')
    assert json.loads(sent) == entry
    announced = json.dumps([{'requestId': 'a', 'location': f'https://{_CDN}/a'}]).encode()
    assert stripper.process_batch_response(sent, announced, {}, 'batch') is None

    scraper = _Scraper()
    proxy = FleasionProxy(
        texture_stripper=stripper,
        cache_scraper=cast('CacheScraper', scraper),
        host_certs={},
        tls_splice=True,
        intercept_hosts={_CDN},
    )
    request = f'GET /a HTTP/1.1\r\nHost: {_CDN}\r\nConnection: close\r\n\r\n'.encode()
    received = asyncio.run(loopback_exchange(proxy, _CDN, request, response))
    head, _, body = received.partition(b'\r\n\r\n')
    return head, body, scraper.captured


def _http(status: str, body: bytes, *headers: str) -> bytes:
    lines = [f'HTTP/1.1 {status}', f'Content-Length: {len(body)}', *headers]
    return '\r\n'.join(lines).encode() + b'\r\n\r\n' + body


@pytest.mark.parametrize(
    ('original', 'served'),
    [(_LARGE_R15, b'large'), (b'R15 small', b'any'), (b'curve', b'any')],
    ids=['passes the filter', 'fails the filter', 'another rig'],
)
def test_a_rig_rule_replaces_only_what_its_filter_lets_through(
    original: bytes, served: bytes, tmp_path: Path
) -> None:
    head, body, _ = _fetch(_rules(tmp_path), _http('200 OK', original))
    assert head.startswith(b'HTTP/1.1 200 ')
    assert body == served


def test_a_removed_rig_is_not_found_but_still_captured(tmp_path: Path) -> None:
    head, body, captured = _fetch(_rules(tmp_path), _http('200 OK', b'R6 original'))
    assert head.startswith(b'HTTP/1.1 404 ')
    assert body == b''
    assert captured == [b'R6 original']


@pytest.mark.parametrize(
    'response',
    [
        b'HTTP/1.1 304 Not Modified\r\nETag: "a"\r\n\r\n',
        _http('206 Partial Content', b'R6', 'Content-Range: bytes 0-1/500'),
        _http('403 Forbidden', b'R6 is not an animation here'),
    ],
    ids=['unchanged', 'partial', 'error'],
)
def test_only_a_whole_original_is_replaced(response: bytes, tmp_path: Path) -> None:
    head, body, captured = _fetch(_rules(tmp_path), response)
    expected_head, _, expected_body = response.partition(b'\r\n\r\n')
    assert head.lower() == expected_head.lower()
    assert body == expected_body
    assert captured == []


def test_a_range_that_spans_the_whole_original_is_replaced(tmp_path: Path) -> None:
    response = _http('206 Partial Content', _LARGE_R15, 'Content-Range: bytes 0-2050/2051')
    assert _fetch(_rules(tmp_path), response)[1] == b'large'


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
def test_only_a_get_is_told_why_an_asset_was_removed(method: str) -> None:
    proxy = FleasionProxy(
        texture_stripper=TextureStripper(StaticReplacements(({}, {1}, {}, {}))),
        cache_scraper=cast('CacheScraper', _Scraper()),
        host_certs={},
        tls_splice=True,
        intercept_hosts={_API},
    )
    request = f'{method} /v1/asset/?id=1 HTTP/1.1\r\nHost: {_API}\r\nConnection: close\r\n\r\n'
    received = asyncio.run(loopback_exchange(proxy, _API, request.encode(), b''))
    head, _, body = received.partition(b'\r\n\r\n')
    assert head.startswith(b'HTTP/1.1 404 ')
    assert bool(body) == (method == 'GET')
