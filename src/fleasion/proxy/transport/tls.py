"""The TLS contexts the proxy presents to Roblox clients."""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fleasion.proxy.errors import best_effort_log
from fleasion.utils.net.http import create_ssl_context
lazy from fleasion.utils.security import certs

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from fleasion.proxy.transport.intercept_scope import InterceptScope


# Temporary Windows compatibility cap for the local interception handshake.
# The upstream client context stays unrestricted. Startup diagnostics may lift
# the cap on machines whose capped loopback handshake fails
PROXY_TLS_MAX_VERSION = ssl.TLSVersion.TLSv1_2


def server_context(
    cert_path: Path, key_path: Path, maximum_version: ssl.TLSVersion
) -> ssl.SSLContext:
    """Build a client-facing context that speaks HTTP/1.1 only."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = maximum_version
    context.set_alpn_protocols(['http/1.1'])
    return context


def upstream_context() -> ssl.SSLContext:
    """Verify Roblox certificates while forcing HTTP/1.1, the only version relayed."""
    context = create_ssl_context()
    context.set_alpn_protocols(['http/1.1'])
    return context


@dataclass(frozen=True, slots=True)
class CertificateAuthority:
    """The proxy's own CA, used to mint leaf certificates for unplanned hosts."""

    cert_path: Path
    key_path: Path
    cache_dir: Path


class LocalTlsContexts:
    """One default multi-host certificate plus per-host leaf certificates.

    In intercept-all mode the SNI callback mints a leaf for any host Roblox
    connects to, so the proxy can decrypt more than its fixed feature hosts.
    """

    def __init__(
        self,
        host_certs: Mapping[str, tuple[Path, Path]],
        default_cert: tuple[Path, Path] | None,
        scope: InterceptScope,
        authority: CertificateAuthority | None = None,
    ) -> None:
        self._scope = scope
        self._authority = authority
        self._max_version = PROXY_TLS_MAX_VERSION
        self._diagnostics_seen: set[str] = set()
        self._hosts = {
            host: server_context(cert, key, self._max_version)
            for host, (cert, key) in host_certs.items()
        }
        self._minted: dict[str, ssl.SSLContext] = {}
        self.default: ssl.SSLContext | None = None
        if default_cert is not None:
            self.default = server_context(*default_cert, self._max_version)
            self.default.set_servername_callback(self._on_server_name)

    @property
    def max_version(self) -> ssl.TLSVersion:
        return self._max_version

    def set_max_version(self, version: ssl.TLSVersion) -> None:
        """Raise or lower the TLS ceiling of every client-facing context."""
        self._max_version = version
        if self.default is not None:
            self.default.maximum_version = version
        for context in (*self._hosts.values(), *self._minted.values()):
            context.maximum_version = version

    def for_host(self, host: str) -> ssl.SSLContext | None:
        """Return the context for *host*, minting a leaf certificate if needed."""
        existing = self._hosts.get(host) or self._minted.get(host)
        if existing is not None:
            return existing
        authority = self._authority
        if authority is None:
            return None
        try:
            cert_path, key_path = certs.generate_host_cert(
                host, authority.cert_path, authority.key_path, authority.cache_dir
            )
            context = server_context(cert_path, key_path, self._max_version)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - Raising here aborts the handshake
            best_effort_log('TLS', f'Could not generate a certificate for {host}: {exc}')
            return None
        self._minted[host] = context
        return context

    def _log_once(self, key: str, message: str) -> None:
        if key in self._diagnostics_seen:
            return
        self._diagnostics_seen.add(key)
        best_effort_log('TLS', message)

    def _on_server_name(
        self,
        ssl_obj: ssl.SSLSocket | ssl.SSLObject,
        server_name: str | None,
        initial: ssl.SSLSocket,
    ) -> None:
        """Pick the certificate for the requested host during the handshake."""
        del initial
        name = (server_name or '').lower()
        if name and self._scope.is_excluded(name):
            self._log_once(
                f'excluded:{name}',
                f'SNI {name} is excluded from interception; using tunnel passthrough',
            )
            return

        # The default certificate covers the planned hosts, but no minted one
        if name in self._hosts:
            self._log_once(
                f'known:{name}', f'SNI matched {name}; using default multi-host certificate'
            )
            return

        # Intercept-all mode decrypts any host with a freshly minted certificate
        if name and self._scope.all_hosts:
            context = self.for_host(name)
            if context is not None:
                ssl_obj.context = context
                self._log_once(
                    f'generated:{name}', f'Generated an on-the-fly certificate for {name}'
                )
                return

        if name:
            self._log_once(
                f'unknown:{name}',
                f'SNI {name} is not intercepted; using default multi-host certificate',
            )
        else:
            self._log_once(
                'missing', 'Client connected without SNI; using default multi-host certificate'
            )
