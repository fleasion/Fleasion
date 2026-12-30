"""The .ROBLOSECURITY cookie only ever goes to Roblox."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock

import pytest

pytest.importorskip('PySide6')

import requests
from requests.adapters import HTTPAdapter
from urllib3 import HTTPResponse

from fleasion.gui import rando_stuff_tab, subplace_joiner_tab
from fleasion.gui.json_viewer import AssetFetcher
from fleasion.gui.subplace_joiner_tab import SubplaceJoinerTab
from fleasion.proxy.addons.cache_scraper import CacheScraper
from fleasion.utils.roblox import auth as roblox_auth
from fleasion.utils.roblox.hosts import is_roblox_host

if TYPE_CHECKING:
    from collections.abc import Callable

COOKIE = '.ROBLOSECURITY=secret;'

FOREIGN_URLS = [
    'https://roblox.com.example.com/a.png',
    'https://notroblox.com/a.png',
    'https://www.roblox.com@example.com/a.png',
    'https://example.com\\.roblox.com/a.png',
    'https://example.com/roblox.com',
]


class _Scraper:
    """Records the requests it is asked for."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str | None]] = []

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, *, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes | None, int | None]:
        raise NotImplementedError

    def https_get(
        self, hostname: str, path: str, *, extra_headers: dict[str, str] | None = None
    ) -> bytes | None:
        self.requests.append((hostname, path, (extra_headers or {}).get('Cookie')))
        return b'data'


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    """The URL and cookie of every request that would reach the network."""
    requests_sent: list[tuple[str, str | None]] = []

    def send(_self: object, request: requests.PreparedRequest, **_kwargs: object) -> object:
        cookie = cast('str | None', request.headers.get('Cookie'))
        requests_sent.append((request.url or '', cookie))
        response = requests.Response()
        response.status_code = 200
        response.raw = Mock()
        response.url = request.url or ''
        response.request = request
        response.__dict__['_content'] = b'data'
        return response

    monkeypatch.setattr(HTTPAdapter, 'send', send)
    monkeypatch.setattr(roblox_auth, 'get_roblosecurity', lambda: 'secret')
    monkeypatch.setattr(AssetFetcher, 'scraper', None)
    return requests_sent


@pytest.mark.parametrize('host', ['roblox.com', 'www.roblox.com', 'a.b.roblox.com', 'WWW.Roblox.com'])
def test_roblox_hosts(host: str) -> None:
    assert is_roblox_host(host)


@pytest.mark.parametrize(
    'host',
    [
        None,
        '',
        'roblox.com.example.com',
        'notroblox.com',
        'robloxxcom',
        'example.com\\.roblox.com',
        'example.com/.roblox.com',
        'roblox.com\n',
    ],
)
def test_other_hosts(host: str | None) -> None:
    assert not is_roblox_host(host)


@pytest.mark.parametrize('with_scraper', [True, False])
@pytest.mark.parametrize('url', FOREIGN_URLS)
def test_json_urls_of_other_hosts_never_get_the_cookie(
    url: str, sent: list[tuple[str, str | None]], monkeypatch: pytest.MonkeyPatch, with_scraper: bool
) -> None:
    scraper = _Scraper()
    monkeypatch.setattr(AssetFetcher, 'scraper', scraper if with_scraper else None)

    AssetFetcher.fetch(url)

    assert scraper.requests == []
    assert [cookie for _url, cookie in sent] == [None]


def test_json_roblox_urls_are_signed_in_through_the_scraper(
    sent: list[tuple[str, str | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    scraper = _Scraper()
    monkeypatch.setattr(AssetFetcher, 'scraper', scraper)

    AssetFetcher.fetch('https://assetdelivery.roblox.com/v1/asset?id=1')

    assert scraper.requests == [('assetdelivery.roblox.com', '/v1/asset?id=1', COOKIE)]
    assert sent == []


@pytest.mark.parametrize(
    ('url', 'fetched'),
    [
        ('https://www.roblox.com/a?id=1', 'https://www.roblox.com/a?id=1'),
        # The cookie never travels unencrypted
        ('http://www.roblox.com/a', 'https://www.roblox.com/a'),
        # Requests would read example.com from this one
        ('https://example.com\\@www.roblox.com/a', 'https://www.roblox.com/a'),
    ],
)
def test_json_roblox_urls_without_a_scraper_go_to_the_checked_host(
    url: str, fetched: str, sent: list[tuple[str, str | None]]
) -> None:
    AssetFetcher.fetch(url)

    assert sent == [(fetched, COOKIE)]


@pytest.mark.parametrize(
    ('location', 'cookies'),
    [
        ('https://example.com/a', [COOKIE, None]),
        ('https://roblox.com.example.com/a', [COOKIE, None]),
        ('https://contentdelivery.roblox.com/a', [COOKIE, COOKIE]),
        ('/a', [COOKIE, COOKIE]),
    ],
)
def test_scraper_redirects_only_keep_the_cookie_on_roblox(
    location: str, cookies: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[dict[str, str]] = []

    def connect(*_args: object) -> tuple[Mock, str]:
        return Mock(), '203.0.113.1'

    def request_once(*_args: object, extra_headers: dict[str, str], timeout: float) -> Mock:
        del timeout
        received.append(extra_headers)
        if len(received) == 1:
            return Mock(status=302, location=location)
        return Mock(status=200, data=b'data')

    monkeypatch.setattr(CacheScraper, '_connect_https_socket', connect)
    monkeypatch.setattr(CacheScraper, '_request_https_once', request_once)
    scraper = CacheScraper(Mock())
    https_get = cast('Callable[..., bytes | None]', scraper.https_get)

    headers = {'Cookie': COOKIE, 'Roblox-Place-Id': '1'}
    assert https_get('assetdelivery.roblox.com', '/v1/asset', extra_headers=headers) == b'data'

    assert [sent_headers.get('Cookie') for sent_headers in received] == cookies
    assert all(sent_headers['Roblox-Place-Id'] == '1' for sent_headers in received)
    assert headers['Cookie'] == COOKIE


class _Joiner(SubplaceJoinerTab):
    """The joiner's account lookups, without its window."""

    @classmethod
    def without_window(cls) -> _Joiner:
        joiner = cls.__new__(cls)
        vars(joiner).update(_proxy_master=None, _qt_destroyed=False, _on_main=Mock())
        return joiner

    def find_user(self) -> None:
        self._resolve_current_user()

    def name_place(self) -> None:
        self._resolve_place_name('1', 'secret')

    def date_place(self) -> None:
        self._fetch_asset_timestamps('1', 'secret', threading.Event())


def _check_account() -> None:
    check = cast('Callable[[str], object]', vars(rando_stuff_tab)['_authenticated_user_response'])
    check('secret')


@pytest.mark.parametrize(
    'look_up',
    [
        _check_account,
        lambda: _Joiner.without_window().find_user(),
        lambda: _Joiner.without_window().name_place(),
        lambda: _Joiner.without_window().date_place(),
    ],
    ids=['account', 'current user', 'place name', 'place dates'],
)
def test_account_lookups_redirected_elsewhere_do_not_take_the_cookie(
    look_up: Callable[[], object], monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[tuple[bool, str | None]] = []

    def send(_self: object, request: requests.PreparedRequest, **_kwargs: object) -> object:
        foreign = (request.url or '').startswith('https://example.com/')
        received.append((foreign, cast('str | None', request.headers.get('Cookie'))))
        response = requests.Response()
        response.status_code = 200 if foreign else 302
        response.headers['Location'] = 'https://example.com/a'
        response.raw = HTTPResponse(body=b'', preload_content=False)
        response.url = request.url or ''
        response.request = request
        response.__dict__['_content'] = b'{}'
        return response

    monkeypatch.setattr(HTTPAdapter, 'send', send)
    monkeypatch.setattr(subplace_joiner_tab, '_wait_for_roblosecurity', lambda: 'secret')

    look_up()

    assert received[:2] == [(False, COOKIE.rstrip(';')), (True, None)]
