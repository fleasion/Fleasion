"""The prescraped games: the catalogue, its scrapes, Roblox's details and the window showing them."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtWidgets import QApplication

from fleasion.gui import prejsons_dialog
from fleasion.prejsons import catalog as catalog_module, roblox, scrapes
from fleasion.prejsons.catalog import CATALOG_URL, Catalog, load_catalog

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

ORIGINALS = f'https://raw.githubusercontent.com/fleasion/scrape-arsenal/{"a" * 40}/originals.json'
REPLACEMENTS = f'https://raw.githubusercontent.com/fleasion/scrape-arsenal/{"a" * 40}/replacements.json'

# Bigger than a 32-bit integer, like many real place IDs
PLACE_ID = 114234929420007

CATALOG = {
    'schema_version': 1,
    'games': [
        {
            'id': 'arsenal',
            'name': 'Arsenal',
            'place_id': PLACE_ID,
            'universe_id': 7,
            'maintainers': [{'name': 'Sky', 'github': 'a'}, {'name': 'Leah', 'github': 'b'}],
            'repo': 'fleasion/scrape-arsenal',
            'commit': 'a' * 40,
            'originals': ORIGINALS,
            'replacements': REPLACEMENTS,
        },
        {
            'id': 'roblox',
            'name': 'Roblox',
            'place_id': None,
            'universe_id': None,
            'maintainers': [{'name': 'Tyler', 'github': 'c'}],
            'repo': 'fleasion/scrape-roblox',
            'commit': 'b' * 40,
            'originals': f'https://raw.githubusercontent.com/fleasion/scrape-roblox/{"b" * 40}/o.json',
            'replacements': None,
        },
    ],
}


class Web:
    """Stands in for every host, answering 404 for unknown URLs."""

    def __init__(self) -> None:
        self.pages: dict[str, bytes] = {CATALOG_URL: json.dumps(CATALOG).encode()}
        self.requests: list[str] = []

    def get(self, url: str, timeout: int = 15) -> bytes:
        del timeout
        self.requests.append(url)
        if url not in self.pages:
            msg = f'404: {url}'
            raise OSError(msg)
        return self.pages[url]


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Web:
    web = Web()
    for module in (catalog_module, roblox, scrapes, prejsons_dialog):
        monkeypatch.setattr(module, 'http_get', web.get)
    monkeypatch.setattr(catalog_module, 'CATALOG_FILE', tmp_path / 'catalog.json')
    monkeypatch.setattr(scrapes, 'SCRAPES_DIR', tmp_path / 'scrapes')
    return web


def test_catalog_falls_back_to_the_last_good_one(web: Web) -> None:
    first = load_catalog()

    # A newer schema this version can't read, then no connection at all
    web.pages[CATALOG_URL] = json.dumps(CATALOG | {'schema_version': 2}).encode()
    assert load_catalog() == first
    del web.pages[CATALOG_URL]
    assert load_catalog() == first


def test_catalog_failure_without_an_earlier_one_is_reported(web: Web) -> None:
    web.pages.clear()
    with pytest.raises(OSError, match='404'):
        load_catalog()


def test_pinned_scrape_is_downloaded_once(web: Web) -> None:
    web.pages[ORIGINALS] = b'{"Guns": [1, 2]}'

    assert scrapes.load_scrape(ORIGINALS) == {'Guns': [1, 2]}
    assert scrapes.load_scrape(ORIGINALS) == {'Guns': [1, 2]}
    assert web.requests == [ORIGINALS]


def test_damaged_saved_scrape_is_downloaded_again(web: Web) -> None:
    web.pages[ORIGINALS] = b'{"Guns": [1, 2]}'
    scrapes.load_scrape(ORIGINALS)
    for saved in scrapes.SCRAPES_DIR.iterdir():
        saved.write_bytes(b'{"Guns"')

    assert scrapes.load_scrape(ORIGINALS) == {'Guns': [1, 2]}


def test_scrape_on_a_branch_is_always_downloaded(web: Web) -> None:
    url = 'https://raw.githubusercontent.com/someone/dump/refs/heads/main/dump.json'
    web.pages[url] = b'[1]'
    assert scrapes.load_scrape(url) == [1]
    web.pages[url] = b'[2]'
    assert scrapes.load_scrape(url) == [2]


def test_only_scrapes_in_the_catalogue_stay_saved(web: Web) -> None:
    old = ORIGINALS.replace('a' * 40, 'c' * 40)
    web.pages |= {ORIGINALS: b'[1]', old: b'[2]'}
    scrapes.load_scrape(ORIGINALS)
    scrapes.load_scrape(old)

    scrapes.forget_old_scrapes(Catalog.model_validate(CATALOG))
    web.requests.clear()
    scrapes.load_scrape(ORIGINALS)
    scrapes.load_scrape(old)
    assert web.requests == [old]


def test_details_are_requested_in_batches(web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    def get(url: str, timeout: int = 15) -> bytes:
        web.get(CATALOG_URL, timeout)
        ids = parse_qs(urlsplit(url).query)['universeIds'][0].split(',')
        assert len(ids) <= 50
        games = [{'id': int(i), 'name': f'Game {i}', 'created': '', 'updated': ''} for i in ids]
        return json.dumps({'data': games}).encode()

    monkeypatch.setattr(roblox, 'http_get', get)
    details = roblox.fetch_details(range(1, 121))
    assert len(details) == 120
    assert details[120].name == 'Game 120'
    assert len(web.requests) == 3


def test_icons_skip_ids_that_would_fail_the_request(web: Web) -> None:
    url = (
        'https://thumbnails.roblox.com/v1/places/gameicons?placeIds=1,2&size=512x512&format=Png'
    )
    icons = [
        {'targetId': 1, 'state': 'Completed', 'imageUrl': 'https://icons.test/1'},
        {'targetId': 2, 'state': 'TemporarilyUnavailable', 'imageUrl': 'https://icons.test/none'},
    ]
    web.pages[url] = json.dumps({'data': icons}).encode()
    assert roblox.fetch_icon_urls([-5, 1, 2, 10**22]) == {1: 'https://icons.test/1'}


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, 'Timed out'
        QApplication.processEvents()
        time.sleep(0.005)


def test_window_shows_the_catalogue(
    web: Web, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(prejsons_dialog, 'CUSTOM_DUMPS_DIR', tmp_path / 'custom')
    for cache in ('_universe_ids', '_details_cache', '_thumb_bytes_cache'):
        monkeypatch.setattr(prejsons_dialog, cache, {})
    monkeypatch.setattr(prejsons_dialog, '_default_thumb_bytes_cache', [b'default'])

    # A custom dump of the same game shares its card details
    (tmp_path / 'custom').mkdir()
    dump = {'name': 'My dump', 'placeId': PLACE_ID, 'github': 'https://dumps.test/mine.json'}
    (tmp_path / 'custom' / 'mine.json').write_text(json.dumps(dump), encoding='utf-8')

    game = {'id': 7, 'name': 'Arsenal!', 'created': '2015-08-18T06', 'updated': '2026-12-23T17'}
    web.pages['https://games.roblox.com/v1/games?universeIds=7'] = json.dumps(
        {'data': [game]}
    ).encode()
    web.pages[ORIGINALS] = b'{"Guns": [1, 2]}'

    opened: list[tuple[object, str]] = []

    def open_viewer(_dialog: object, data: object, title: str) -> None:
        opened.append((data, title))

    monkeypatch.setattr(prejsons_dialog.PreJsonsDialog, '_open_viewer', open_viewer)

    dialog = prejsons_dialog.PreJsonsDialog()
    workers = vars(dialog)['_workers']
    cards = vars(dialog)['_cards']
    _wait_until(lambda: bool(cards) and not workers)

    assert [card.game_name for card in cards] == ['Arsenal!', 'Roblox', 'Arsenal!']
    assert cards[0].credit_label.text().endswith('Sky, Leah')
    assert cards[0].updated_label.text().endswith('2026-12-23')
    assert dialog.status_label.text() == '3 games'
    assert not cards[1].replacements_btn.isVisibleTo(dialog)

    # The catalogue already knew the universe ID
    assert not any('/universe' in url for url in web.requests)

    cards[0].assets_btn.click()
    _wait_until(lambda: bool(opened))
    assert opened == [({'Guns': [1, 2]}, 'Arsenal (Assets)')]

    _wait_until(lambda: not workers)
    dialog.deleteLater()
    app.processEvents()
