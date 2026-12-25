"""The joiner changes only the join it started, and lists every game joined."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.gui import subplace_joiner_tab as module
from fleasion.gui.subplace_joiner_tab import SubplaceJoinerTab
from fleasion.proxy.addons import JoinedGames
from fleasion.proxy.flow import FlowResponse, ProxyFlow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

PLACE, OTHER = 222, 999
JOB = '31c26527-4db5-4d36-80c7-b58fa772fc2a'


@pytest.fixture
def games(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> JoinedGames:
    monkeypatch.setattr(module, '_primary_settings_path', lambda: tmp_path / 'settings.json')
    monkeypatch.setattr(module, '_legacy_settings_path', lambda: tmp_path / 'legacy.json')
    return JoinedGames()


@pytest.fixture
def new_tab(
    games: JoinedGames, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[], SubplaceJoinerTab]]:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(module, '_wait_for_roblosecurity', lambda *_a, **_k: None)
    monkeypatch.setattr(SubplaceJoinerTab, '_search_worker', lambda *_a: None)
    monkeypatch.setattr(SubplaceJoinerTab, '_fetch_place_name', lambda *_a: None)
    tabs: list[SubplaceJoinerTab] = []

    def build() -> SubplaceJoinerTab:
        tabs.append(SubplaceJoinerTab(proxy_master=SimpleNamespace(joined_games=games)))
        return tabs[-1]

    yield build
    for widget in tabs:
        widget.deleteLater()
    app.processEvents()


@pytest.fixture
def tab(new_tab: Callable[[], SubplaceJoinerTab]) -> SubplaceJoinerTab:
    return new_tab()


def _flow(body: object, path: str = '/v1/join-game') -> ProxyFlow:
    return ProxyFlow(
        f'POST {path} HTTP/1.1'.encode(),
        {b'content-type': b'application/json'},
        json.dumps(body).encode(),
        'gamejoin.roblox.com',
    )


def _answer(tab: SubplaceJoinerTab, flow: ProxyFlow, status: int = 2) -> None:
    flow.response = FlowResponse(b'HTTP/1.1 200 OK', json.dumps({'status': status}).encode())
    tab.response(flow)
    QApplication.processEvents()


@pytest.mark.parametrize('sent', [{}, {'isTeleport': False}])
def test_armed_join_becomes_a_teleport_to_its_server(
    tab: SubplaceJoinerTab, sent: dict[str, object]
) -> None:
    tab._arm_join(PLACE, JOB)
    flow = _flow({'placeId': PLACE, **sent})
    tab.request(flow)
    assert json.loads(flow.request.content) == {
        'placeId': PLACE, 'isTeleport': True, 'gameId': JOB,
    }
    assert flow.request.url.endswith('/v1/join-game-instance')


def test_join_of_another_place_is_left_alone(tab: SubplaceJoinerTab) -> None:
    tab._arm_join(PLACE, JOB)
    flow = _flow({'placeId': OTHER})
    before = flow.request.content
    tab.request(flow)
    assert flow.request.content == before
    assert flow.request.url.endswith('/v1/join-game')


def test_armed_join_expires(tab: SubplaceJoinerTab, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, '_ARMED_JOIN_SECONDS', 0.0)
    tab._arm_join(PLACE, JOB)
    flow = _flow({'placeId': PLACE})
    tab.request(flow)
    assert json.loads(flow.request.content) == {'placeId': PLACE}


def test_join_stays_armed_until_roblox_is_ready(tab: SubplaceJoinerTab) -> None:
    tab._arm_join(PLACE, '')
    for status, teleports in ((0, True), (2, True), (2, False)):
        flow = _flow({'placeId': PLACE})
        tab.request(flow)
        assert ('isTeleport' in json.loads(flow.request.content)) is teleports
        _answer(tab, flow, status)


def test_unreadable_join_is_reported_and_stays_armed_for_a_retry(tab: SubplaceJoinerTab) -> None:
    tab.join_unreadable()
    QApplication.processEvents()
    assert tab._join_notice.isHidden()
    tab._arm_join(PLACE, JOB)
    tab.join_unreadable()
    QApplication.processEvents()
    assert not tab._join_notice.isHidden()
    flow = _flow({'placeId': PLACE})
    tab.request(flow)
    assert json.loads(flow.request.content)['gameId'] == JOB
    _answer(tab, flow)
    assert tab._join_notice.isHidden()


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
    tab: SubplaceJoinerTab, games: JoinedGames, path: str
) -> None:
    _join(games, {'placeId': PLACE}, path, status=0)
    assert tab.recent_ids == []
    _join(games, {'placeId': PLACE}, path)
    _join(games, {'placeId': OTHER}, path)
    assert tab.recent_ids == [str(OTHER), str(PLACE)]
    assert tab.PlaceID_search.text() == str(OTHER)


def test_following_a_friend_uses_the_place_in_the_response(
    tab: SubplaceJoinerTab, games: JoinedGames
) -> None:
    _join(games, {'userIdToFollow': 1}, '/v1/join-user', joinScript={'PlaceId': PLACE})
    assert tab.recent_ids == [str(PLACE)]


def test_moving_inside_the_listed_game_keeps_the_list_and_recents(
    tab: SubplaceJoinerTab, games: JoinedGames
) -> None:
    _join(games, {'placeId': PLACE})
    tab._card_by_place_id = {PLACE: object(), OTHER: object()}
    _join(games, {'placeId': OTHER, 'isTeleport': True})
    assert tab.recent_ids == [str(PLACE)]
    assert tab.PlaceID_search.text() == str(PLACE)
    _join(games, {'placeId': OTHER})
    assert tab.recent_ids == [str(OTHER), str(PLACE)]
    assert len(tab._card_by_place_id) == 2


def test_teleport_to_another_game_is_listed(tab: SubplaceJoinerTab, games: JoinedGames) -> None:
    tab._card_by_place_id = {PLACE: object()}
    _join(games, {'placeId': OTHER, 'isTeleport': True})
    assert tab.recent_ids == [str(OTHER)]


@pytest.mark.parametrize('body', [[], {}, {'placeId': 'x'}, {'placeId': None}])
def test_join_without_a_usable_place_is_ignored(
    tab: SubplaceJoinerTab, games: JoinedGames, body: object
) -> None:
    tab.request(_flow(body))
    _join(games, body)
    assert tab.recent_ids == []


def test_games_joined_with_the_window_closed_are_saved_then_listed(
    new_tab: Callable[[], SubplaceJoinerTab], games: JoinedGames, tmp_path: Path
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
