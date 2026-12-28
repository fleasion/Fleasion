"""JoinedGames: notices every game Roblox joins, for the Subplace Joiner's recent games."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

from fleasion.proxy.gamejoin import JOIN_PATH_PREFIX
from fleasion.utils.formats.json_types import as_json_object, require_object_dict

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.proxy.flow import ProxyFlow

JOIN_READY: Final = 2


@dataclass(frozen=True, slots=True)
class JoinedPlace:
    """A place Roblox was let into, and whether a game teleported the player there."""

    place_id: str
    teleported: bool = False


def join_request_body(flow: ProxyFlow) -> dict[str, object]:
    """Return a join request's JSON object, or an empty one when it has none."""
    try:
        return dict(require_object_dict(json.loads(flow.request.content)))
    except TypeError, ValueError:
        return {}


def ready_join_response(flow: ProxyFlow) -> dict[str, object] | None:
    """Return the response to a join that was let in, or None for anything else."""
    path = urlparse(flow.request.pretty_url).path
    if flow.response is None or not path.startswith(JOIN_PATH_PREFIX):
        return None
    try:
        data = dict(require_object_dict(flow.response.json()))
    except TypeError, ValueError:
        return None
    return data if data.get('status') == JOIN_READY else None


def _join_script(response: dict[str, object]) -> dict[str, object]:
    return dict(as_json_object(response.get('joinScript')) or {})


def _joined_place_id(flow: ProxyFlow, response: dict[str, object]) -> str:
    """Return the place joined, or an empty string when neither side names it.

    Following a friend asks for a player, so only the response names the place.
    """
    place_id = str(
        join_request_body(flow).get('placeId') or _join_script(response).get('PlaceId') or ''
    )
    return place_id if place_id.isdigit() else ''


class JoinedGames:
    """Passes each joined place to the open joiner tab, or saves it while there is none."""

    def __init__(self) -> None:
        # The last place joined while no tab was open to list it
        self.unlisted = ''
        self.listener: Callable[[JoinedPlace], bool] | None = None
        self.save: Callable[[str], None] | None = None
        self.track: Callable[[str, str], None] | None = None

        # Places being teleported to, noted before another feature marks a join as a teleport
        self._teleports: set[str] = set()

        # The games joined so far, by universe ID
        self._universes: set[str] = set()

    def request(self, flow: ProxyFlow) -> None:
        if not urlparse(flow.request.pretty_url).path.startswith(JOIN_PATH_PREFIX):
            return
        body = join_request_body(flow)
        place_id = str(body.get('placeId'))
        if body.get('isTeleport') is True:
            self._teleports.add(place_id)
        else:
            self._teleports.discard(place_id)

    def response(self, flow: ProxyFlow) -> None:
        data = ready_join_response(flow)
        if data is None:
            return
        place_id = _joined_place_id(flow, data)
        if not place_id:
            return
        joined = JoinedPlace(place_id, teleported=place_id in self._teleports)
        self._teleports.discard(place_id)

        universe_id = str(_join_script(data).get('UniverseId') or '')
        if self.track is not None:
            self.track(place_id, universe_id)

        # A teleport inside a game already joined, such as from its lobby to a match
        if joined.teleported and universe_id in self._universes:
            return
        if universe_id:
            self._universes.add(universe_id)

        if self.listener is not None and self.listener(joined):
            self.unlisted = ''
            return
        self.unlisted = place_id

        # Without the tab's list of places, a teleport cannot be told apart from
        # a move inside the game already saved
        if self.save is not None and not joined.teleported:
            self.save(place_id)
