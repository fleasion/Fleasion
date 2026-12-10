"""What a session needs from the proxy that owns it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from concurrent.futures import Executor

    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.custom_fflags import CustomFFlagModifier
    from fleasion.proxy.addons.texture_stripper import TextureStripper
    from fleasion.proxy.client_settings.cache import ClientSettingsCaches
    from fleasion.proxy.diagnostics.asset_trace import AssetTrace
    from fleasion.proxy.diagnostics.traffic_watch import AssetTrafficWatch
    from fleasion.proxy.inspection.traffic import TrafficInspector
    from fleasion.proxy.session.batch_routes import BatchRouteSignal
    from fleasion.proxy.transport.intercept_scope import InterceptScope
    from fleasion.proxy.transport.upstream_pool import UpstreamPool
    from fleasion.proxy.types import AutoReplaceRule, ModuleInterceptor


class SessionHost(Protocol):
    """The proxy-wide components and settings shared by every session.

    Sessions only read them, at call time, so settings changed from the GUI
    apply to the next request of an already open connection.
    """

    # Feature add-ons
    @property
    def texture_stripper(self) -> TextureStripper: ...

    @property
    def cache_scraper(self) -> CacheScraper: ...

    @property
    def custom_fflag_modifier(self) -> CustomFFlagModifier | None: ...

    # Feature settings
    @property
    def module_interceptors(self) -> Sequence[ModuleInterceptor]: ...

    @property
    def auto_replace_rules(self) -> Sequence[AutoReplaceRule]: ...

    @property
    def asset_trace(self) -> AssetTrace: ...

    @property
    def intercept(self) -> InterceptScope: ...

    # Shared session state
    @property
    def executor(self) -> Executor | None: ...

    @property
    def client_settings(self) -> ClientSettingsCaches: ...

    @property
    def batch_routes(self) -> BatchRouteSignal: ...

    @property
    def traffic_watch(self) -> AssetTrafficWatch: ...

    @property
    def inspector(self) -> TrafficInspector: ...

    @property
    def upstreams(self) -> UpstreamPool: ...

    def preserve_unmodified_wire(self, host: str) -> bool: ...
