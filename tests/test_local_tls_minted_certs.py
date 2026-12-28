"""Certificates minted while a client connects, as intercept-all mode does."""

from __future__ import annotations

import ssl
from typing import TYPE_CHECKING

from fleasion.proxy.transport.intercept_scope import InterceptScope
from fleasion.proxy.transport.tls import CertificateAuthority, LocalTlsContexts
from fleasion.utils.security.certs import generate_ca, generate_host_cert, generate_multi_host_cert

if TYPE_CHECKING:
    from pathlib import Path

_PLANNED = 'gamejoin.roblox.com'
_UNPLANNED = 'example.roblox.com'


def _handshake(server_context: ssl.SSLContext, ca_cert: Path, host: str) -> None:
    """Shake hands in memory, raising when the certificate does not fit *host*."""
    to_client, to_server = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = ssl.create_default_context(cafile=str(ca_cert)).wrap_bio(
        to_client, to_server, server_hostname=host
    )
    server = server_context.wrap_bio(to_server, to_client, server_side=True)
    for _ in range(4):
        for side in (client, server):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                continue
    assert client.version() is not None


def test_a_minted_certificate_serves_every_connection_to_its_host(tmp_path: Path) -> None:
    ca_cert, ca_key = generate_ca(tmp_path)
    contexts = LocalTlsContexts(
        {_PLANNED: generate_host_cert(_PLANNED, ca_cert, ca_key, tmp_path)},
        generate_multi_host_cert('default', {_PLANNED}, ca_cert, ca_key, tmp_path),
        InterceptScope({_PLANNED}, all_hosts=True, excluded_hosts=()),
        CertificateAuthority(ca_cert, ca_key, tmp_path),
    )
    assert contexts.default is not None

    for host in (_UNPLANNED, _UNPLANNED, _PLANNED, _UNPLANNED):
        _handshake(contexts.default, ca_cert, host)
