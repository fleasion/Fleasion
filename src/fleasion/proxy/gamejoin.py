"""The Roblox endpoints that let a Player into a game."""

from __future__ import annotations

from typing import Final

from .roblox_hosts import GAMEJOIN_HOST

GAMEJOIN_ORIGIN: Final = f'https://{GAMEJOIN_HOST}'
JOIN_PATH_PREFIX: Final = '/v1/join-'
"""What the path of every join starts with, following a friend included."""

JOIN_GAME: Final = '/v1/join-game'
JOIN_GAME_INSTANCE: Final = '/v1/join-game-instance'
"""Joins one server, named by its job ID."""

JOIN_PLAY_TOGETHER_GAME: Final = '/v1/join-play-together-game'
JOIN_PRIVATE_GAME: Final = '/v1/join-private-game'
JOIN_RESERVED_GAME: Final = '/v1/join-reserved-game'

PUBLIC_JOIN_PATHS: Final = (JOIN_GAME, JOIN_PLAY_TOGETHER_GAME, JOIN_GAME_INSTANCE)
"""Joins of a place's public servers, which can be redirected to another one."""
