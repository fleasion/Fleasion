"""Playtime per game, kept in playtime.json."""

from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, NotRequired, TypedDict, cast

from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import CONFIG_DIR
from fleasion.utils.roblox.game_state import GameState

if TYPE_CHECKING:
    from pathlib import Path

# Longest gap credited at once, so sleep or hibernation is not counted
_MAX_GAP = 60.0


class Game(TypedDict):
    places: list[str]
    seconds: float
    last: float
    days: NotRequired[dict[str, float]]
    # Removed from the library, but still counted in case it is added again
    hidden: NotRequired[bool]


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_game(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    game = cast('dict[str, object]', value)
    places, days = game.get('places'), game.get('days', {})
    return (
        isinstance(places, list)
        and places != []
        and all(isinstance(place, str) for place in cast('list[object]', places))
        and _is_number(game.get('seconds'))
        and _is_number(game.get('last'))
        and isinstance(game.get('hidden', False), bool)
        and isinstance(days, dict)
        and all(_is_number(seconds) for seconds in cast('dict[str, object]', days).values())
    )


def _parse_games(text: str) -> dict[str, Game]:
    """Return the saved games, or raise TypeError or ValueError when they are invalid."""
    data: object = json.loads(text)
    if not isinstance(data, dict):
        msg = 'playtime is not an object'
        raise TypeError(msg)
    games = cast('dict[str, object]', data)
    if not all(_is_game(game) for game in games.values()):
        msg = 'playtime has a malformed game'
        raise ValueError(msg)
    return cast('dict[str, Game]', games)


def _today() -> date:
    return datetime.now().astimezone().date()


def recent_seconds(game: Game) -> float:
    """Return the time played in the past two weeks."""
    first = (_today() - timedelta(days=13)).isoformat()
    return sum(s for day, s in game.get('days', {}).items() if day >= first)


class Playtime:
    """Time played per universe, or per place while its universe is unknown."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._games: dict[str, Game] | None = None
        self._writable = True
        self._current = ''
        self._since = 0.0
        self._state = GameState()

    def _load(self) -> dict[str, Game]:
        if self._games is not None:
            return self._games
        games: dict[str, Game] = {}
        path = CONFIG_DIR / 'playtime.json'
        try:
            games = _parse_games(path.read_text('utf-8'))
        except FileNotFoundError:
            pass
        except OSError as exc:
            # Leave a file that could not be read alone rather than overwrite it
            self._writable = False
            log_buffer.log('playtime', f'Failed to read playtime, so none is saved: {exc}')
        except (TypeError, ValueError) as exc:
            log_buffer.log('playtime', f'Setting aside an invalid playtime file: {exc}')
            self._set_aside(path)
        self._games = games
        return games

    def _set_aside(self, path: Path) -> None:
        """Keep an invalid file under another name, so tracking can start over."""
        try:
            path.replace(path.with_name(f'playtime.{time.time_ns()}.bak'))
        except OSError as exc:
            self._writable = False
            log_buffer.log('playtime', f'Failed to set it aside, so none is saved: {exc}')

    def _save(self) -> None:
        if not self._writable:
            return
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            temp = CONFIG_DIR / 'playtime.tmp'
            temp.write_text(json.dumps(self._load()), 'utf-8')
            temp.replace(CONFIG_DIR / 'playtime.json')
        except OSError as exc:
            log_buffer.log('playtime', f'Failed to save playtime: {exc}')

    def _merge(self, key: str, places: list[str]) -> Game:
        games = self._load()
        game = games.setdefault(key, {'places': [], 'seconds': 0.0, 'last': 0.0})
        for other in [k for k, g in games.items() if k != key and set(g['places']) & set(places)]:
            old = games.pop(other)
            if other == self._current:
                self._current = key
            if not old.get('hidden'):
                game.pop('hidden', None)
            game['seconds'] += old['seconds']
            game['last'] = max(game['last'], old['last'])
            places = [*old['places'], *places]
            days = game.setdefault('days', {})
            for day, seconds in old.get('days', {}).items():
                days[day] = days.get(day, 0.0) + seconds
        game['places'] = list(dict.fromkeys([*game['places'], *places]))
        return game

    def _credit(self) -> None:
        now = time.monotonic()
        game = self._load().get(self._current)
        if game is not None:
            gap = min(now - self._since, _MAX_GAP)
            game['seconds'] += gap
            days = game.setdefault('days', {})
            today = _today().isoformat()
            days[today] = days.get(today, 0.0) + gap
            game['last'] = time.time()
        self._since = now

    def start(self, place_id: str, universe_id: str) -> None:
        with self._lock:
            self._credit()
            key = universe_id or self._key_of(place_id) or f'p{place_id}'
            game = self._merge(key, [place_id])
            game['last'] = time.time()
            game.pop('hidden', None)
            self._current = key
            self._state.reset(time.time(), game['places'])
            self._save()

    def tick(self, *, running: bool) -> None:
        with self._lock:
            if not self._current:
                return
            if not running:
                self._current = ''
            elif self._state.poll():
                self._credit()
                self._save()
            else:
                # In the app but out of the game, so pause
                self._since = time.monotonic()

    def _key_of(self, place_id: str) -> str:
        return next((k for k, g in self._load().items() if place_id in g['places']), '')

    def add(self, place_id: str) -> None:
        with self._lock:
            if self._key_of(place_id):
                self.show([place_id])
            else:
                self._merge(f'p{place_id}', [place_id])
                self._save()

    def show(self, places: list[str]) -> None:
        """Bring back the removed games that have any of these places."""
        with self._lock:
            hidden = [
                g
                for g in self._load().values()
                if g.get('hidden') and set(g['places']) & set(places)
            ]
            for game in hidden:
                game.pop('hidden', None)
            if hidden:
                self._save()

    def link(self, places: list[str]) -> None:
        """Group places known to share a game, main place first, without adding unplayed games."""
        with self._lock:
            keys = [k for p in places if (k := self._key_of(p))]
            if keys:
                game = self._merge(min(keys, key=lambda k: k.startswith('p')), places)
                # The library names and opens a game by its first place
                game['places'] = list(dict.fromkeys([*places, *game['places']]))
                self._save()

    def remove(self, place_id: str) -> list[str]:
        """Hide a game, keeping its playtime, and return its places."""
        with self._lock:
            # A place without playtime is kept too, or a favorite would be listed again
            game = self._merge(self._key_of(place_id) or f'p{place_id}', [place_id])
            game['hidden'] = True
            self._save()
            return list(game['places'])

    def games(self, listed: list[str]) -> list[Game]:
        """Return every game not removed, plus listed places that have no playtime."""
        with self._lock:
            games = [g.copy() for g in self._load().values()]
            for game in games:
                # A join on the proxy thread may add a day while the copy is read
                if 'days' in game:
                    game['days'] = game['days'].copy()
        known = {p for g in games for p in g['places']}
        return [g for g in games if not g.get('hidden')] + [
            Game(places=[p], seconds=0.0, last=0.0) for p in dict.fromkeys(listed) if p not in known
        ]


PLAYTIME = Playtime()
