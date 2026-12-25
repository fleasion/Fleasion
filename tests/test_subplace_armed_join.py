"""The joiner changes only the join it started, and lists every game joined."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.gui import subplace_joiner_tab as module
from fleasion.gui.subplace_joiner_tab import SubplaceJoinerTab
from fleasion.proxy.flow import FlowResponse, ProxyFlow

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PLACE, OTHER = 222, 999
JOB = '31c26527-4db5-4d36-80c7-b58fa772fc2a'


@pytest.fixture
def tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SubplaceJoinerTab]:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(module, '_primary_settings_path', lambda: tmp_path / 'settings.json')
    monkeypatch.setattr(module, '_legacy_settings_path', lambda: tmp_path / 'legacy.json')
    monkeypatch.setattr(module, '_wait_for_roblosecurity', lambda *_a, **_k: None)
    monkeypatch.setattr(SubplaceJoinerTab, '_search_worker', lambda *_a: None)
    monkeypatch.setattr(SubplaceJoinerTab, '_fetch_place_name', lambda *_a: None)
    widget = SubplaceJoinerTab()
    yield widget
    widget.deleteLater()
    app.processEvents()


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


def test_unreadable_join_is_dropped_and_reported(tab: SubplaceJoinerTab) -> None:
    tab.join_unreadable()
    QApplication.processEvents()
    assert tab._join_notice.isHidden()
    tab._arm_join(PLACE, JOB)
    tab.join_unreadable()
    QApplication.processEvents()
    assert not tab._join_notice.isHidden()
    flow = _flow({'placeId': PLACE})
    tab.request(flow)
    assert json.loads(flow.request.content) == {'placeId': PLACE}
    tab._arm_join(PLACE, JOB)
    QApplication.processEvents()
    assert tab._join_notice.isHidden()


@pytest.mark.parametrize('path', ['/v1/join-game', '/v1/join-private-game', '/v1/join-reserved-game'])
def test_joined_game_is_listed_and_added_to_recents(tab: SubplaceJoinerTab, path: str) -> None:
    _answer(tab, _flow({'placeId': PLACE}, path), status=0)
    assert tab.recent_ids == []
    _answer(tab, _flow({'placeId': PLACE}, path))
    _answer(tab, _flow({'placeId': OTHER}, path))
    assert tab.recent_ids == [str(OTHER), str(PLACE)]
    assert tab.PlaceID_search.text() == str(OTHER)


@pytest.mark.parametrize('body', [[], {}, {'placeId': 'x'}, {'placeId': None}])
def test_join_without_a_usable_place_is_ignored(tab: SubplaceJoinerTab, body: object) -> None:
    tab.request(_flow(body))
    _answer(tab, _flow(body))
    assert tab.recent_ids == []
