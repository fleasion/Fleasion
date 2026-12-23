"""Names, dates and icons of games, from Roblox."""

from __future__ import annotations

from itertools import batched
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel, Field

from fleasion.utils.net.http import http_get

if TYPE_CHECKING:
    from collections.abc import Iterable

_TIMEOUT = 10

# The most IDs Roblox accepts in one request
_GAMES_PER_REQUEST = 50
_ICONS_PER_REQUEST = 100

_MAX_ID = 2**63 - 1


class GameDetails(NamedTuple):
    name: str
    created: str
    updated: str


class _PlaceUniverse(BaseModel):
    universe_id: int | None = Field(alias='universeId')


class _Game(BaseModel):
    id: int
    name: str
    created: str
    updated: str


class _Games(BaseModel):
    data: list[_Game]


class _Icon(BaseModel):
    place_id: int = Field(alias='targetId')
    state: str
    image_url: str | None = Field(default=None, alias='imageUrl')


class _Icons(BaseModel):
    data: list[_Icon]


def _joined(ids: Iterable[int]) -> str:
    return ','.join(map(str, ids))


def fetch_universe_id(place_id: int) -> int | None:
    url = f'https://apis.roblox.com/universes/v1/places/{place_id}/universe'
    return _PlaceUniverse.model_validate_json(http_get(url, timeout=_TIMEOUT)).universe_id


def fetch_details(universe_ids: Iterable[int]) -> dict[int, GameDetails]:
    """Return the details of each game Roblox knows, by universe ID."""
    details: dict[int, GameDetails] = {}
    for batch in batched(universe_ids, _GAMES_PER_REQUEST, strict=False):
        url = f'https://games.roblox.com/v1/games?universeIds={_joined(batch)}'
        games = _Games.model_validate_json(http_get(url, timeout=_TIMEOUT)).data
        details |= {game.id: GameDetails(game.name, game.created, game.updated) for game in games}
    return details


def fetch_icon_urls(place_ids: Iterable[int]) -> dict[int, str]:
    """Return the icon URL of each game that has one, by place ID."""
    # Roblox refuses the whole request if one ID is out of range
    usable = (place_id for place_id in place_ids if 0 < place_id <= _MAX_ID)

    urls: dict[int, str] = {}
    for batch in batched(usable, _ICONS_PER_REQUEST, strict=False):
        url = (
            'https://thumbnails.roblox.com/v1/places/gameicons'
            f'?placeIds={_joined(batch)}&size=512x512&format=Png'
        )
        icons = _Icons.model_validate_json(http_get(url, timeout=_TIMEOUT)).data
        urls |= {
            icon.place_id: icon.image_url
            for icon in icons
            if icon.state == 'Completed' and icon.image_url
        }
    return urls
