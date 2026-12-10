"""Warns when a game join is not followed by any asset traffic."""

from __future__ import annotations

import asyncio
import time
from typing import Final

from fleasion.proxy.errors import best_effort_log

ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS: Final = 20.0
"""A join followed by no asset traffic for this long suggests assets bypass the proxy."""


class AssetTrafficWatch:
    """Watches for the asset traffic that should follow each game join."""

    def __init__(self) -> None:
        self._last_gamejoin_time = 0.0
        self._last_asset_traffic_time = 0.0
        self._generation = 0
        self._tasks: set[asyncio.Task[None]] = set()

    def note_asset_traffic(self) -> None:
        """Record an asset request, which ends the current watch."""
        self._last_asset_traffic_time = time.monotonic()

    def note_gamejoin(self) -> None:
        """Start watching for the asset traffic that should follow a join."""
        self._last_gamejoin_time = time.monotonic()
        self._generation += 1
        task = asyncio.create_task(
            self._warn_if_asset_traffic_missing(self._generation, self._last_gamejoin_time)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _warn_if_asset_traffic_missing(self, generation: int, gamejoin_time: float) -> None:
        await asyncio.sleep(ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS)

        # A later join restarts the watch, and any asset request ends it
        if generation != self._generation:
            return
        if self._last_asset_traffic_time >= gamejoin_time:
            return
        best_effort_log(
            'ProxyDiag',
            'Game join traffic was intercepted, but no assetdelivery/CDN requests reached Fleasion '
            f'within {ASSET_TRAFFIC_MISSING_DIAGNOSTIC_SECONDS:.0f}s. '
            'Possible asset traffic bypass: IPv6 loopback, stale DNS cache, hosts-file protection, '
            'or security/VPN filtering.',
        )
