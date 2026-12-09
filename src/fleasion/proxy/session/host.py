"""What a session needs from the proxy that owns it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Sequence
    from concurrent.futures import Executor

    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.custom_fflags import CustomFFlagModifier
    from fleasion.proxy.addons.texture_stripper import TextureStripper
    from fleasion.proxy.asset_trace import AssetTrace
    from fleasion.proxy.client_settings_cache import ClientSettingsLocalCache
    from fleasion.proxy.inspection.traffic import TrafficInspector
    from fleasion.proxy.types import AutoReplaceRule, ModuleInterceptor
    from fleasion.proxy.upstream import UpstreamConnectResult


class SessionHost(Protocol):
    """The proxy-wide state and services shared by every session.

    Everything is read at call time, so settings changed from the GUI apply
    to the next request of an already open connection.
    """

    texture_stripper: TextureStripper
    cache_scraper: CacheScraper
    custom_fflag_modifier: CustomFFlagModifier | None
    inspector: TrafficInspector

    # Feature settings
    @property
    def asset_trace(self) -> AssetTrace: ...

    @property
    def module_interceptors(self) -> Sequence[ModuleInterceptor]: ...

    @property
    def auto_replace_rules(self) -> Sequence[AutoReplaceRule]: ...

    @property
    def intercept_all_hosts(self) -> bool: ...

    @property
    def executor(self) -> Executor | None: ...

    # Client settings caches shared across sessions
    @property
    def client_settings_cache(self) -> ClientSettingsLocalCache | None: ...

    @property
    def client_settings_dictionaries(self) -> dict[str, bytes]: ...

    @property
    def client_settings_max_hold_seconds(self) -> float: ...

    # Upstream connections
    async def connect_upstream(self, host: str) -> UpstreamConnectResult: ...

    def preserve_unmodified_wire(self, host: str) -> bool: ...

    def note_upstream_fallback(self, host: str, result: UpstreamConnectResult) -> None: ...

    def report_upstream_failure(self, host: str, error: str) -> None: ...

    # Asset batches publish CDN routes that concurrent CDN requests wait for
    def batch_route_change_event(self) -> asyncio.Event: ...

    def signal_batch_route_change(self) -> None: ...

    # Traffic diagnostics
    def note_asset_traffic(self) -> None: ...

    def note_gamejoin_traffic(self) -> None: ...
