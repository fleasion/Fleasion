"""Avatar rigs an animation can be authored for."""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping


class Rig(StrEnum):
    """The body rig an animation's poses target."""

    R6 = 'R6'
    """The classic six-part rig."""

    R15 = 'R15'
    """The fifteen-part rig."""

    UNKNOWN = 'unknown'
    """Not a player animation, or its poses could not be read."""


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
