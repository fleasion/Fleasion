"""What clearing the Roblox cache reports back."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CacheDeletion:
    """The outcome of clearing the cache."""

    messages: list[str]
    """What each step did, in order."""

    complete: bool
    """Whether everything that should be deleted is gone."""
