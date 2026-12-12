"""Fleasion's groupings of the avatar rigs animations move, by ``libfleasion.animation.Rig``."""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from libfleasion.animation import Rig

if TYPE_CHECKING:
    from collections.abc import Mapping


PLAYER_RIGS: Final = (Rig.R6, Rig.R15)
"""The rigs a player animation can be converted between."""

VIRTUAL_ANIMATION_RIGS: Final[Mapping[str, Rig]] = MappingProxyType(
    {
        'R6Animation': Rig.R6,
        'R15Animation': Rig.R15,
        'NonPlayerAnimation': Rig.UNKNOWN,
    }
)
"""Virtual replacement keys that target animations by the rig they move."""
