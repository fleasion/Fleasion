"""The joiner changes only the join it started, and lists every game joined."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.gui import subplace_joiner_tab as module
from fleasion.gui.subplace_joiner_tab import SubplaceJoinerTab
from fleasion.proxy.addons import JoinedGames
from fleasion.proxy.flow import FlowResponse, ProxyFlow
from fleasion.utils import playtime

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from fleasion.gui.subplace_joiner_tab import SubplaceGameCard

PLACE, OTHER = 222, 999
JOB = '31c26527-4db5-4d36-80c7-b58fa772fc2a'


class _ProxyMaster:
    def __init__(self, joined_games: JoinedGames) -> None:
        self.joined_games = joined_games

    def roblox_env_proxy_url(self) -> str:
        raise AssertionError

    def hosts_intercepts_host(self, host: str) -> bool:
        raise AssertionError(host)

    def hosts_upstream_ip(self, host: str) -> str | None:
        raise AssertionError(host)


class _Tab(SubplaceJoinerTab):
    """The tab without its network lookups."""

    def _resolve_current_user(self) -> None:
        pass

    def _search_worker(self, place_id: str, cancel_event: threading.Event) -> None:
        pass

    def _fetch_place_name(self, place_id: str, callback: Callable[[str], object]) -> None:
        pass

    def arm(self, place_id: int, job_id: str = '') -> None:
        self._arm_join(place_id, job_id)

    def list_places(self, *place_ids: int) -> None:
        self._card_by_place_id = dict.fromkeys(place_ids, cast('SubplaceGameCard', None))

    def add_cards(self, root: int, *place_ids: int) -> None:
        self._add_new_cards([(f'Place {i}', None, None, i, root) for i in place_ids])

    def listed_places(self) -> list[int]:
        return list(self._card_by_place_id)

    def shows_notice(self) -> bool:
        QApplication.processEvents()
        return not self._join_notice.isHidden()


@pytest.fixture
def games(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> JoinedGames:
    monkeypatch.setattr(module, '_primary_settings_path', lambda: tmp_path / 'settings.json')
    monkeypatch.setattr(module, '_legacy_settings_path', lambda: tmp_path / 'legacy.json')
    return JoinedGames()


@pytest.fixture
def new_tab(games: JoinedGames) -> Iterator[Callable[[], _Tab]]:
    app = QApplication.instance() or QApplication([])
    tabs: list[_Tab] = []

    def build() -> _Tab:
        tabs.append(_Tab(proxy_master=_ProxyMaster(games)))
        return tabs[-1]

    yield build
    for widget in tabs:
        widget.deleteLater()
    app.processEvents()


@pytest.fixture
def tab(new_tab: Callable[[], _Tab]) -> _Tab:
    return new_tab()


def _flow(body: object, path: str = '/v1/join-game') -> ProxyFlow:
    return ProxyFlow(
        f'POST {path} HTTP/1.1'.encode(),
        {b'content-type': b'application/json'},
        json.dumps(body).encode(),
        'gamejoin.roblox.com',
    )


def _answer(tab: _Tab, flow: ProxyFlow, status: int = 2) -> None:
    flow.response = FlowResponse(b'HTTP/1.1 200 OK', json.dumps({'status': status}).encode())
    tab.response(flow)
    QApplication.processEvents()


@pytest.mark.parametrize('sent', [{}, {'isTeleport': False}])
def test_armed_join_becomes_a_teleport_to_its_server(
    tab: _Tab, sent: dict[str, object]
) -> None:
    tab.arm(PLACE, JOB)
    flow = _flow({'placeId': PLACE, **sent})
    tab.request(flow)
    assert json.loads(flow.request.content) == {
        'placeId': PLACE, 'isTeleport': True, 'gameId': JOB,
    }
    assert flow.request.url.endswith('/v1/join-game-instance')


def test_join_of_another_place_is_left_alone(tab: _Tab) -> None:
    tab.arm(PLACE, JOB)
    flow = _flow({'placeId': OTHER})
    before = flow.request.content
    tab.request(flow)
    assert flow.request.content == before
    assert flow.request.url.endswith('/v1/join-game')


def test_armed_join_expires(tab: _Tab, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, '_ARMED_JOIN_SECONDS', 0.0)
    tab.arm(PLACE, JOB)
    flow = _flow({'placeId': PLACE})
    tab.request(flow)
    assert json.loads(flow.request.content) == {'placeId': PLACE}


def test_join_stays_armed_until_roblox_is_ready(tab: _Tab) -> None:
    tab.arm(PLACE)
    for status, teleports in ((0, True), (2, True), (2, False)):
        flow = _flow({'placeId': PLACE})
        tab.request(flow)
        assert ('isTeleport' in json.loads(flow.request.content)) is teleports
        _answer(tab, flow, status)


def test_unreadable_join_is_reported_and_stays_armed_for_a_retry(tab: _Tab) -> None:
    tab.join_unreadable()
    assert not tab.shows_notice()
    tab.arm(PLACE, JOB)
    tab.join_unreadable()
    assert tab.shows_notice()
    flow = _flow({'placeId': PLACE})
    tab.request(flow)
    assert json.loads(flow.request.content)['gameId'] == JOB
    _answer(tab, flow)
    assert not tab.shows_notice()


def _join(games: JoinedGames, body: object, path: str = '/v1/join-game', **response: object) -> None:
    flow = _flow(body, path)
    games.request(flow)
    payload = {'status': 2, **response}
    flow.response = FlowResponse(b'HTTP/1.1 200 OK', json.dumps(payload).encode())
    games.response(flow)
    QApplication.processEvents()


@pytest.mark.parametrize(
    'path', ['/v1/join-game', '/v1/join-private-game', '/v1/join-reserved-game']
)
def test_joined_game_is_listed_and_added_to_recents(
    tab: _Tab, games: JoinedGames, path: str
) -> None:
    _join(games, {'placeId': PLACE}, path, status=0)
    assert tab.recent_ids == []
    _join(games, {'placeId': PLACE}, path)
    _join(games, {'placeId': OTHER}, path)
    assert tab.recent_ids == [str(OTHER), str(PLACE)]
    assert tab.PlaceID_search.text() == str(OTHER)


def test_following_a_friend_uses_the_place_in_the_response(
    tab: _Tab, games: JoinedGames
) -> None:
    _join(games, {'userIdToFollow': 1}, '/v1/join-user', joinScript={'PlaceId': PLACE})
    assert tab.recent_ids == [str(PLACE)]


def test_moving_inside_the_listed_game_keeps_the_list_and_recents(
    tab: _Tab, games: JoinedGames
) -> None:
    _join(games, {'placeId': PLACE})
    tab.list_places(PLACE, OTHER)
    _join(games, {'placeId': OTHER, 'isTeleport': True})
    assert tab.recent_ids == [str(PLACE)]
    assert tab.PlaceID_search.text() == str(PLACE)
    _join(games, {'placeId': OTHER})
    assert tab.recent_ids == [str(OTHER), str(PLACE)]
    assert tab.listed_places() == [PLACE, OTHER]


def test_teleport_inside_a_joined_game_keeps_what_is_being_browsed(
    tab: _Tab, games: JoinedGames
) -> None:
    _join(games, {'placeId': PLACE}, joinScript={'UniverseId': 1})
    tab.PlaceID_search.setText('5')
    tab.on_search_clicked()
    _join(games, {'placeId': 111, 'isTeleport': True}, joinScript={'UniverseId': 1})
    assert tab.recent_ids == ['5', str(PLACE)]
    _join(games, {'placeId': OTHER, 'isTeleport': True}, joinScript={'UniverseId': 2})
    assert tab.recent_ids == [str(OTHER), '5', str(PLACE)]


def test_place_joined_from_its_card_is_not_added_to_recents(
    tab: _Tab, games: JoinedGames
) -> None:
    _join(games, {'placeId': PLACE})
    tab.list_places(PLACE, OTHER)
    tab.arm(OTHER)
    _join(games, {'placeId': OTHER})
    assert tab.recent_ids == [str(PLACE)]


def test_reopened_tab_keeps_the_last_search(
    new_tab: Callable[[], _Tab], games: JoinedGames
) -> None:
    tab = new_tab()
    _join(games, {'placeId': PLACE})
    tab.PlaceID_search.setText('5')
    tab.on_search_clicked()
    assert new_tab().recent_ids == ['5', str(PLACE)]


def test_recents_are_limited(tab: _Tab) -> None:
    for place_id in range(1, 61):
        tab.add_recent_place_id(str(place_id))
    assert tab.recent_ids == [str(place_id) for place_id in range(60, 10, -1)]


def test_teleport_to_another_game_is_listed(tab: _Tab, games: JoinedGames) -> None:
    tab.list_places(PLACE)
    _join(games, {'placeId': OTHER, 'isTeleport': True})
    assert tab.recent_ids == [str(OTHER)]


@pytest.mark.parametrize('body', [[], {}, {'placeId': 'x'}, {'placeId': None}])
def test_join_without_a_usable_place_is_ignored(
    tab: _Tab, games: JoinedGames, body: object
) -> None:
    tab.request(_flow(body))
    _join(games, body)
    assert tab.recent_ids == []


def test_games_joined_with_the_window_closed_are_saved_then_listed(
    new_tab: Callable[[], _Tab], games: JoinedGames, tmp_path: Path
) -> None:
    settings = tmp_path / 'settings.json'
    settings.write_text(
        json.dumps({'recent_ids': ['5', str(PLACE)], 'favorites': ['7'], 'custom_names': {'7': 'x'}})
    )
    games.save = SubplaceJoinerTab.save_recent_place_id
    _join(games, {'placeId': PLACE})
    _join(games, {'placeId': 111, 'isTeleport': True})
    saved = json.loads(settings.read_text())
    assert saved == {
        'recent_ids': [str(PLACE), '5'], 'favorites': ['7'], 'custom_names': {'7': 'x'},
    }
    tab = new_tab()
    assert tab.PlaceID_search.text() == '111'
    assert tab.recent_ids == ['111', str(PLACE), '5']


def test_unreadable_settings_are_not_overwritten(games: JoinedGames, tmp_path: Path) -> None:
    settings = tmp_path / 'settings.json'
    settings.write_text('{broken')
    games.save = SubplaceJoinerTab.save_recent_place_id
    _join(games, {'placeId': PLACE})
    assert settings.read_text() == '{broken'


def test_every_join_let_in_is_tracked(games: JoinedGames) -> None:
    tracked: list[tuple[str, str]] = []
    games.track = lambda place, universe: tracked.append((place, universe))
    _join(games, {'placeId': PLACE}, status=0, joinScript={'UniverseId': 1})
    assert tracked == []
    _join(games, {'placeId': PLACE}, joinScript={'UniverseId': 1})
    # A teleport inside the game is tracked too, though it is not listed
    _join(games, {'placeId': 111, 'isTeleport': True}, joinScript={'UniverseId': 1})
    assert tracked == [(str(PLACE), '1'), ('111', '1')]


def test_subplace_joined_from_its_card_shares_its_games_row(
    tab: _Tab, games: JoinedGames, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(playtime, 'CONFIG_DIR', tmp_path)
    tracker = playtime.Playtime()
    monkeypatch.setattr(module, 'PLAYTIME', tracker)
    games.track = tracker.start
    tab.add_cards(PLACE, OTHER, PLACE)
    tab.arm(OTHER)
    _join(games, {'placeId': OTHER}, joinScript={'UniverseId': 1})
    rows = tracker.games([str(PLACE)])
    assert [row['places'] for row in rows] == [[str(PLACE), str(OTHER)]]
