"""Who made a Roblox asset or game, as Roblox's web APIs number them."""

from __future__ import annotations

from enum import IntEnum


class CreatorType(IntEnum):
    """A creator's kind, as web API fields such as ``creatorType`` give it.

    The engine's ``Enum.CreatorType`` numbers them from 0 instead.
    """

    User = 1
    """A user's account."""

    Group = 2
    """A group."""
