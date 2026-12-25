"""The single upstream connection a session forwards its requests on."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from fleasion.proxy.http.responses import proxy_error_response
from fleasion.proxy.roblox_hosts import ASSET_DELIVERY_HOST, CDN_HOSTS
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    import asyncio

    from fleasion.proxy.transport.upstream import UpstreamConnectResult

    from .client_writer import ClientWriter
    from .host import SessionHost


class UpstreamLink:
    """Opens the upstream connection on first use and reopens it after Roblox closes it.

    A session handed an already authenticated upstream, such as a TLS splice,
    uses that connection once and never silently replaces it.
    """

    def __init__(
        self,
        host_name: str,
        proxy: SessionHost,
        client: ClientWriter,
        supplied: UpstreamConnectResult | None = None,
    ) -> None:
        self._host_name = host_name
        self._proxy = proxy
        self._client = client
        self._supplied = supplied
        self._supplied_used = False
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._failure_hint_logged = False

    @property
    def reader(self) -> asyncio.StreamReader:
        if self._reader is None:
            msg = 'Upstream connection is not open'
            raise RuntimeError(msg)
        return self._reader

    @property
    def writer(self) -> asyncio.StreamWriter:
        if self._writer is None:
            msg = 'Upstream connection is not open'
            raise RuntimeError(msg)
        return self._writer

    @property
    def is_open(self) -> bool:
        return (
            self._reader is not None and self._writer is not None and not self._writer.is_closing()
        )

    async def ensure(self, path_for_log: str) -> bool:
        """Make sure a connection is open, answering the client with a 502 when none can be."""
        if self.is_open:
            return True

        # An authenticated connection must not be swapped for a fresh one
        if self._supplied is not None:
            if self._supplied_used:
                return False
            result = self._supplied
            self._supplied_used = True
        else:
            result = await self._proxy.upstreams.connect(self._host_name)

        self._reader = result.reader
        self._writer = result.writer
        if result.reader is not None and result.writer is not None:
            self._proxy.upstreams.note_fallback(self._host_name, result)
            return True

        await self._report_failure(path_for_log, result)
        return False

    async def _report_failure(self, path_for_log: str, result: UpstreamConnectResult) -> None:
        host = self._host_name
        log_buffer.log(
            'Proxy',
            f'Upstream connect failed for {host}{path_for_log[:180]}; tried '
            f'{result.error or "no targets attempted"}',
        )

        # Explain once per session why assets stopped loading
        if host in {ASSET_DELIVERY_HOST, *CDN_HOSTS} and not self._failure_hint_logged:
            self._failure_hint_logged = True
            hint = (
                ' The system denied it, as a firewall, antivirus or VPN filter does.'
                if result.access_denied
                else ''
            )
            log_buffer.log(
                'Proxy',
                f'Some assets may not load: Fleasion could not open outbound TLS to {host}.{hint}',
            )
            self._proxy.upstreams.report_failure(host, result)

        self._client.write(
            proxy_error_response(
                502,
                f'Fleasion could not connect upstream to {host}. See Fleasion logs for details.',
            )
        )
        with contextlib.suppress(Exception):
            await self._client.drain()

    def close(self) -> None:
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()
