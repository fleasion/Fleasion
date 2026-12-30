"""Builders for proxy collaborators that tests attach to fake proxy masters."""

from __future__ import annotations

import asyncio
import itertools
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from fleasion.config.settings import Settings
from fleasion.config.types import ProxyMode
from fleasion.proxy.options import RuntimeOptions
from fleasion.proxy.replacement_index import ReplacementSnapshot
from fleasion.proxy.runtime.linux_client import LinuxClientSession
from fleasion.proxy.transport.upstream import UpstreamConnectResult
from fleasion.utils.linux.client_keys import LinuxClientKey

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    from fleasion.config.replacements import FilteredReplacements
    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.addons.texture_stripper import CdnMatch, TextureStripper
    from fleasion.proxy.master import ProxyMaster
    from fleasion.proxy.server import FleasionProxy
    from fleasion.utils.linux.client_registry import LinuxClientInstallation

    type StreamHandler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def linux_session(
    key: str | None = None,
    *,
    installation: LinuxClientInstallation | None = None,
    env_proxy_override_key: str | None = None,
    hosts_keylog_active: bool = False,
    native_keylog_armed: bool = False,
) -> LinuxClientSession:
    """A Linux client session in the given state, without touching the system."""
    session = LinuxClientSession(installation)
    # Real sessions only ever hold enum members, which identity checks rely on
    session.key = LinuxClientKey(key) if key is not None else session.key
    session.env_proxy_override_key = (
        LinuxClientKey(env_proxy_override_key) if env_proxy_override_key is not None else None
    )
    session.hosts_keylog_active = hosts_keylog_active
    session.native_keylog_armed = native_keylog_armed
    return session


class RecordingWriter:
    """Stands in for the writer to an upstream server, keeping what it is sent."""

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    @staticmethod
    def is_closing() -> bool:
        return False


class DisabledFeature:
    """Stands in for an addon a test does not exercise: always switched off."""

    @staticmethod
    def is_enabled() -> bool:
        return False

    @staticmethod
    def custom_flags_enabled() -> bool:
        return False

    @staticmethod
    def prepare_for_player_launch() -> None:
        return None

    @staticmethod
    def prime_startup_flag_cache() -> bool:
        return False


_ADDONS = ('username_spoofer', 'profile_picture_spoofer', 'custom_fflag_modifier')


def attach_runtime(proxy: ProxyMaster) -> ProxyMaster:
    """Give a ``ProxyMaster.__new__`` double the state ``__init__`` sets.

    Addons the test has not set are switched off, and the Linux session starts
    empty so the host's configured client never leaks into a test.
    """
    proxy._init_runtime_state(LinuxClientSession(None))  # pyright: ignore[reportPrivateUsage]
    vars(proxy).setdefault('runtime', RuntimeOptions())
    vars(proxy).setdefault('replacements', StaticReplacements())
    for name in _ADDONS:
        vars(proxy).setdefault(name, DisabledFeature())
    return proxy


def fake_settings(**overrides: object) -> Settings:
    """Settings as ProxyMaster sees them on a fresh install in Hosts mode, with overrides."""
    return Settings.model_validate(
        {'proxy_mode': ProxyMode.HOSTS, 'clear_cache_on_launch': False, **overrides}
    )


#
# Replacement maps
#

_NO_MAPS: ReplacementMaps = ({}, set(), {}, {})


_SOURCE_GENERATIONS = itertools.count(1)
"""Gives every static source its own generation, so swapping sources reads as a rebuild."""


class StaticReplacements:
    """A replacement source holding the maps a test gives it."""

    def __init__(
        self,
        maps: ReplacementMaps = _NO_MAPS,
        filtered: FilteredReplacements | None = None,
        enabled_configs: tuple[str, ...] = (),
    ) -> None:
        self._snapshot = ReplacementSnapshot(maps, filtered or {}, enabled_configs)
        self.generation = next(_SOURCE_GENERATIONS)

    def current(self) -> ReplacementSnapshot:
        return self._snapshot


class ConfigReplacements:
    """A replacement source over a test config's ``get_all_replacements``.

    Like the real index, it makes a new snapshot only when the maps change,
    so cached routes survive repeated reads of the same maps. Bumping the
    fake's ``replacements_generation`` stands in for a rebuild.
    """

    def __init__(self, config: object) -> None:
        self._config = config
        self._snapshot: ReplacementSnapshot | None = None
        self._generation: object = None

    @property
    def generation(self) -> int:
        generation = getattr(self._config, 'replacements_generation', 0)
        return generation if isinstance(generation, int) else 0

    def current(self) -> ReplacementSnapshot:
        config: Any = self._config
        maps: ReplacementMaps = config.get_all_replacements()
        getter: Any = getattr(config, 'get_filtered_replacements', None)
        filtered: FilteredReplacements = getter() if getter is not None else {}
        enabled = tuple(getattr(config, 'enabled_configs', ()))
        generation = getattr(config, 'replacements_generation', 0)
        candidate = ReplacementSnapshot(maps, filtered, enabled)
        if self._snapshot is None or self._snapshot != candidate or generation != self._generation:
            self._snapshot = candidate
            self._generation = generation
        return self._snapshot


def replacements_from(config: object) -> ConfigReplacements:
    """Serve a test config's maps to a texture stripper."""
    return ConfigReplacements(config)


def use_replacements(stripper: TextureStripper, maps: ReplacementMaps) -> None:
    """Make ``maps`` the stripper's current maps, as the index would after a rebuild."""
    current = stripper.replacements.current()
    if current.maps != maps:
        stripper.replacements = StaticReplacements(maps, current.filtered, current.enabled_configs)


def cdn_route(stripper: TextureStripper, host: str, path: str) -> CdnMatch | None:
    """The route a CDN request gets, rebuilding an expired one as the CDN feature does."""
    return stripper.check_cdn_request(host, path) or stripper.resolve_expired_route(host, path)


class FakeReplacements(ConfigReplacements):
    """A replacement source built from the callables a fake stripper used to hold."""

    def __init__(
        self,
        *,
        get_all_replacements: Callable[[], object],
        get_filtered_replacements: Callable[[], object] | None = None,
    ) -> None:
        fake = SimpleNamespace(get_all_replacements=get_all_replacements)
        if get_filtered_replacements is not None:
            fake.get_filtered_replacements = get_filtered_replacements
        super().__init__(fake)


#
# Real sessions
#


@asynccontextmanager
async def loopback_session(
    proxy: FleasionProxy, host: str, upstream: StreamHandler
) -> AsyncGenerator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    """The client's end of a real session, in which ``upstream`` answers as Roblox.

    The proxy is stopped afterwards.
    """

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection('127.0.0.1', upstream_port)
        try:
            await proxy.serve_decrypted_http_session(
                reader, writer, host, UpstreamConnectResult(up_reader, up_writer, 'test', 'local')
            )
        finally:
            up_writer.close()
            writer.close()

    upstream_server = await asyncio.start_server(upstream, '127.0.0.1', 0)
    upstream_port = upstream_server.sockets[0].getsockname()[1]
    async with upstream_server, await asyncio.start_server(serve, '127.0.0.1', 0) as server:
        reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
        try:
            yield reader, writer
        finally:
            writer.close()
            await proxy.stop()

            # The servers wait for connections a failed test left open
            server.close_clients()
            upstream_server.close_clients()


async def loopback_exchange(
    proxy: FleasionProxy, host: str, request: bytes, response: bytes
) -> bytes:
    """Send a request through a real session that Roblox answers with these bytes.

    The request has to ask for the connection to be closed. The proxy is
    stopped afterwards.
    """

    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b'\r\n\r\n')
        writer.write(response)
        await writer.drain()
        writer.close()

    async with loopback_session(proxy, host, upstream) as (reader, writer):
        writer.write(request)
        return await asyncio.wait_for(reader.read(), timeout=5)
