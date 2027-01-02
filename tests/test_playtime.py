from __future__ import annotations

# These tests set the clock and inspect the saved state directly.
# pyright: reportPrivateUsage=false

import json
import os
from typing import TYPE_CHECKING

import pytest

from fleasion.utils import playtime
from fleasion.utils.roblox.game_state import GameState

if TYPE_CHECKING:
    from pathlib import Path

_JOIN = "{}Z,1.0,1,6 [FLog::Output] ! Joining game 'x' place 10 at 1.2.3.4\n"
_LEAVE = '{}Z,2.0,1,6 [FLog::SingleSurfaceApp] leaveUGCGameInternal\n'
_JOIN_TIME = 1_798_000_000.0
_STAMP = '2026-12-23T04:26:40.000'


def _in_game(_state: GameState) -> bool:
    return True


class _Clock:
    now = 1000.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(playtime, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(playtime.time, 'monotonic', lambda: clock.now)
    monkeypatch.setattr(GameState, 'poll', _in_game)
    return clock


def test_time_is_credited_saved_and_capped(clock: _Clock, tmp_path: Path) -> None:
    tracker = playtime.Playtime()
    tracker.start('10', '777')
    clock.now += 5
    tracker.tick(running=True)
    clock.now += 9000
    tracker.tick(running=True)

    saved = json.loads((tmp_path / 'playtime.json').read_text('utf-8'))
    assert saved['777']['seconds'] == 65.0
    assert playtime.recent_seconds(playtime.Playtime().games([])[0]) == 65.0


def test_linking_places_keeps_counting_the_current_game(clock: _Clock) -> None:
    tracker = playtime.Playtime()
    tracker.start('11', '777')
    # A join whose response names no universe
    tracker.start('10', '')
    tracker.link(['10', '11'])
    clock.now += 30
    tracker.tick(running=True)

    (game,) = tracker.games([])
    assert game['seconds'] == 30.0
    assert set(game['places']) == {'10', '11'}


@pytest.mark.parametrize(
    'text',
    [
        '',
        '{"1": ',
        '[]',
        'null',
        '{"1": 5}',
        '{"1": {"places": ["1"], "last": 0}}',
        '{"1": {"places": [], "seconds": 1, "last": 0}}',
        '{"1": {"places": ["1"], "seconds": 1, "last": 0, "days": []}}',
    ],
)
def test_invalid_file_is_kept_aside_and_tracking_recovers(
    clock: _Clock, tmp_path: Path, text: str
) -> None:
    (tmp_path / 'playtime.json').write_text(text, 'utf-8')
    tracker = playtime.Playtime()
    tracker.start('10', '777')
    clock.now += 5
    tracker.tick(running=True)

    (backup,) = tmp_path.glob('playtime.*.bak')
    assert backup.read_text('utf-8') == text
    assert playtime.Playtime().games([])[0]['seconds'] == 5.0


def test_unreadable_file_is_not_overwritten(clock: _Clock, tmp_path: Path) -> None:
    del clock
    # Reading a folder as a file raises an OSError on every platform
    (tmp_path / 'playtime.json').mkdir()
    tracker = playtime.Playtime()
    tracker.start('10', '777')
    assert [path.name for path in tmp_path.iterdir()] == ['playtime.json']


def test_removed_game_keeps_counting_and_returns_with_its_playtime(clock: _Clock) -> None:
    tracker = playtime.Playtime()
    tracker.start('10', '777')
    clock.now += 30
    tracker.tick(running=True)
    assert tracker.remove('10') == ['10']
    # Still a favorite, which must not bring it back
    assert tracker.games(['10']) == []

    clock.now += 20
    tracker.tick(running=True)
    # Removal and playtime both survive a restart
    tracker = playtime.Playtime()
    assert tracker.games(['10']) == []
    tracker.add('10')
    assert [game['seconds'] for game in tracker.games([])] == [50.0]


def test_removed_favorite_without_playtime_stays_removed(clock: _Clock) -> None:
    del clock
    tracker = playtime.Playtime()
    tracker.remove('10')
    assert tracker.games(['10']) == []
    tracker.show(['10'])
    assert [game['places'] for game in tracker.games(['10'])] == [['10']]


def test_playing_a_removed_game_brings_it_back(clock: _Clock) -> None:
    tracker = playtime.Playtime()
    tracker.start('10', '777')
    clock.now += 30
    tracker.tick(running=True)
    tracker.remove('10')
    tracker.start('11', '777')
    assert [game['seconds'] for game in tracker.games([])] == [30.0]


def test_linking_leaves_a_removed_game_removed(clock: _Clock) -> None:
    del clock
    tracker = playtime.Playtime()
    tracker.start('10', '777')
    tracker.remove('10')
    tracker.link(['10', '11'])
    assert tracker.games([]) == []


def _write(path: Path, text: str, mtime: float) -> None:
    with path.open('a', encoding='utf-8') as file:
        file.write(text)
    os.utime(path, (mtime, mtime))


@pytest.mark.parametrize('other', ['b_Player_2_last.log', 'b_Player_2_CrashHandler_last.log'])
def test_newer_log_does_not_undo_leaving(tmp_path: Path, other: str) -> None:
    first = tmp_path / 'a_Player_1_last.log'
    state = GameState(tmp_path)
    state.reset(_JOIN_TIME, ['10'])
    _write(first, _JOIN.format(_STAMP), 100)
    assert state.poll()

    # The leave and the new log both arrive between two looks
    _write(first, _LEAVE.format(_STAMP), 200)
    _write(tmp_path / other, 'started\n', 300)
    assert not state.poll()
    assert not state.poll()


def test_next_join_is_followed_into_a_new_log(tmp_path: Path) -> None:
    state = GameState(tmp_path)
    state.reset(_JOIN_TIME, ['10'])
    _write(tmp_path / 'a_Player_1_last.log', _JOIN.format(_STAMP) + _LEAVE.format(_STAMP), 100)
    assert not state.poll()

    second = tmp_path / 'b_Player_2_last.log'
    state.reset(_JOIN_TIME, ['10'])
    _write(second, _JOIN.format(_STAMP), 200)
    assert state.poll()
    _write(second, _LEAVE.format(_STAMP), 300)
    assert not state.poll()


def test_unseen_join_of_another_game_does_not_resume_the_count(tmp_path: Path) -> None:
    log = tmp_path / 'a_Player_1_last.log'
    state = GameState(tmp_path)
    state.reset(_JOIN_TIME, ['10', '11'])
    _write(log, _JOIN.format(_STAMP) + _LEAVE.format(_STAMP), 100)
    assert not state.poll()
    # An ID that only starts the same is another place
    for place in ('99', '100'):
        _write(log, _JOIN.format(_STAMP).replace('place 10 ', f'place {place} '), 200)
        assert not state.poll()
    _write(log, _JOIN.format(_STAMP).replace('place 10 ', 'place 11 '), 300)
    assert state.poll()


def test_linking_puts_the_main_place_first(clock: _Clock) -> None:
    del clock
    tracker = playtime.Playtime()
    tracker.start('101', '777')
    tracker.link(['100', '101'])
    assert tracker.games([])[0]['places'] == ['100', '101']


def test_games_are_copies(clock: _Clock) -> None:
    tracker = playtime.Playtime()
    tracker.start('10', '777')
    clock.now += 5
    tracker.tick(running=True)
    tracker.games([])[0].get('days', {}).clear()
    assert playtime.recent_seconds(tracker.games([])[0]) == 5.0
