"""Custom game dumps: games the user adds to the prescraped ones from a file, a URL or a form."""

from __future__ import annotations

import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TypedDict, cast

from fleasion.localization import tr
from fleasion.utils import ORIGINALS_DIR, PREJSONS_DIR, REPLACEMENTS_DIR, log_buffer
from fleasion.utils.formats.json_types import as_object_dict, as_object_list
from fleasion.utils.net.http import http_get

if TYPE_CHECKING:
    from collections.abc import Callable

CUSTOM_DUMPS_DIR = PREJSONS_DIR / 'custom_dumps'

_DOWNLOADS_AT_ONCE: Final = 8
_TIMEOUT_SECONDS: Final = 15

_FETCH_ERRORS = (OSError, ValueError, HTTPException)
"""What a failed download, an unreadable file or bad JSON raises."""

type _LinkedFile = Literal['github', 'replacement']
"""A file a game links to: its assets or its replacements."""


class GameEntry(TypedDict):
    """A game on a card of the PreJsons browser."""

    name: str
    created: str
    updated: str
    credit: str
    placeId: int | None
    github: str
    replacement: str


type CustomGame = tuple[GameEntry, Path]
"""A game of a custom dump, and the file its dump is saved in."""


class DumpImportError(ValueError):
    """A dump that can't be imported, with a message for the user."""


#
# Reading dumps
#


def _number(value: object) -> int | None:
    if not isinstance(value, str | int | float):
        return None
    try:
        return int(value)
    except OverflowError, ValueError:
        return None


def _normalize_entry(entry: dict[str, object]) -> GameEntry | None:
    """A game's entry under the keys Fleasion uses, or None without a name or place."""

    def first(*keys: str) -> str:
        return str(next((entry[key] for key in keys if entry.get(key)), ''))

    place_id = _number(entry.get('placeId') or entry.get('place_id') or entry.get('id'))
    name = first('name', 'game') or (f'Place {place_id}' if place_id else '')
    if not name:
        return None
    return {
        'name': name,
        'created': first('created'),
        'updated': first('updated'),
        'credit': first('credit', 'Credit', 'Owner', 'owner', 'author', 'Author'),
        'placeId': place_id,
        'github': first('github'),
        'replacement': first('replacement', 'Replacement'),
    }


def games_in(dump: object) -> list[GameEntry]:
    """The usable games of a dump: one game on its own, or several under ``games``."""
    root = as_object_dict(dump)
    if root is None:
        return []
    if 'games' not in root and (
        isinstance(root.get('name'), str) or root.get('placeId') is not None
    ):
        root = {'games': [root]}

    entries: list[dict[str, object]] = []
    by_name = as_object_dict(root.get('games'))
    if by_name is not None:
        entries.extend(
            {'name': name, **(as_object_dict(game) or {})} for name, game in by_name.items()
        )
    else:
        listed = as_object_list(root.get('games')) or []
        entries.extend(entry for game in listed if (entry := as_object_dict(game)) is not None)
    return [game for entry in entries if (game := _normalize_entry(entry)) is not None]


def load_custom_dumps() -> list[CustomGame]:
    """The games of every saved dump."""
    try:
        CUSTOM_DUMPS_DIR.mkdir(parents=True, exist_ok=True)
        paths = sorted(CUSTOM_DUMPS_DIR.glob('*.json'))
    except OSError as exc:
        log_buffer.log('PreJsons', f'Could not list the custom dumps: {exc}')
        return []

    games: list[CustomGame] = []
    for path in paths:
        try:
            dump = json.loads(path.read_text(encoding='utf-8', errors='ignore'))
        except (OSError, ValueError) as exc:
            log_buffer.log('PreJsons', f'Could not load the custom dump {path.name}: {exc}')
            continue
        games.extend((game, path) for game in games_in(dump))
    return games


#
# Importing dumps
#


def read_dump(location: str) -> object:
    """Read a dump from a file or a URL, which can take many seconds. Raises `DumpImportError`."""
    if Path(location).is_file():
        try:
            return cast('object', json.loads(Path(location).read_text('utf-8', errors='ignore')))
        except _FETCH_ERRORS as exc:
            raise DumpImportError(
                tr('ui.gui.prejsons_dialog.could_not_read_file_value', value0=exc)
            ) from exc

    if not location.startswith(('http://', 'https://')):
        raise DumpImportError(tr('ui.gui.prejsons_dialog.enter_a_url_or_path_to_a'))
    try:
        return cast('object', json.loads(http_get(location, timeout=_TIMEOUT_SECONDS)))
    except _FETCH_ERRORS as exc:
        raise DumpImportError(
            tr('ui.gui.prejsons_dialog.could_not_fetch_json_value', value0=exc)
        ) from exc


def import_dump(dump: object, *, stopped: Callable[[], bool]) -> list[CustomGame]:
    """Save a dump with copies of the files its games link to, which can take many seconds.

    Parameters
    ----------
    dump
        The dump, as parsed from JSON.
    stopped
        Tells whether the user gave up on the import, asked before anything is saved.

    Returns
    -------
    list[CustomGame]
        The games in it, or none once stopped.

    Raises
    ------
    DumpImportError
        If the dump has no usable games or can't be saved.
    """
    games = games_in(dump)
    if not games:
        raise DumpImportError(tr('ui.gui.prejsons_dialog.no_valid_game_entries_found_check_the'))

    # Every linked file is fetched before any is saved
    links: list[tuple[GameEntry, _LinkedFile, Path]] = []
    for game in games:
        for key, directory in _linked_file_directories():
            if game[key].strip():
                links.append((game, key, directory / f'{_safe_filename(game["name"])}.json'))

    def fetch(link: tuple[GameEntry, _LinkedFile, Path]) -> bytes | None:
        game, key, _path = link
        return None if stopped() else _fetch(game[key].strip())

    with ThreadPoolExecutor(max_workers=_DOWNLOADS_AT_ONCE) as pool:
        fetched = list(pool.map(fetch, links))
    if stopped():
        return []

    # A game keeps its link to a file that could not be copied
    for (game, key, path), data in zip(links, fetched, strict=True):
        if data is None:
            continue
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError as exc:
            log_buffer.log('PreJsons', f'Could not save {path.name}: {exc}')
        else:
            game[key] = str(path)

    dump_path = CUSTOM_DUMPS_DIR / f'{uuid.uuid4().hex}.json'
    try:
        CUSTOM_DUMPS_DIR.mkdir(parents=True, exist_ok=True)
        dump_path.write_text(json.dumps({'games': games}, indent=2), encoding='utf-8')
    except OSError as exc:
        raise DumpImportError(
            tr('ui.gui.prejsons_dialog.could_not_save_value', value0=exc)
        ) from exc
    return [(game, dump_path) for game in games]


def _linked_file_directories() -> tuple[tuple[_LinkedFile, Path], ...]:
    """Where the copies of each kind of linked file go, as with the catalogue's own games."""
    return (('github', ORIGINALS_DIR), ('replacement', REPLACEMENTS_DIR))


def _fetch(location: str) -> bytes | None:
    """A linked file from a URL or a path, or None if it can't be read."""
    try:
        if location.startswith(('http://', 'https://')):
            return http_get(location, timeout=_TIMEOUT_SECONDS)
        return Path(location).read_bytes()
    except _FETCH_ERRORS as exc:
        log_buffer.log('PreJsons', f'Could not copy {location}: {exc}')
        return None


def _safe_filename(name: str) -> str:
    """A name without the characters Windows refuses in file names."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')[:128] or 'dump'
