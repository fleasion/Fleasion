"""TLS splice keys, and what the proxy has verified by decrypting with them."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from fleasion.proxy.system import host_os
from fleasion.proxy.transport.splice_keys import KeyProvider
from fleasion.utils.linux.client_keys import SOBER_SESSION_IDENTITY, LinuxClientKey
from fleasion.utils.linux.clients.sober_bootstrap_keys import native_keylog_path
lazy from fleasion.utils.linux import client_registry as linux_clients

if TYPE_CHECKING:
    import asyncio


def new_key_provider(client_key: LinuxClientKey | None) -> KeyProvider:
    """Create a fresh key provider scoped to one client, never reusing TLS secrets."""
    keylog = os.environ.get('FLEASION_SPLICE_KEYLOG')
    native_keylog = (
        native_keylog_path()
        if not keylog and client_key is LinuxClientKey.SOBER and host_os.IS_LINUX
        else None
    )
    return KeyProvider(
        Path(keylog) if keylog else None,
        linux_client_key=client_key,
        sober_native_keylog=native_keylog,
    )


class SpliceState:
    """The key provider spliced connections read secrets from.

    Splicing relays the client's own TLS and decrypts it with secrets read
    from the client, so Fleasion needs no trusted CA. Decrypted traffic from
    Sober also proves which Flatpak session the running client belongs to.
    """

    def __init__(self, *, enabled: bool, client_key: LinuxClientKey | None) -> None:
        self.client_key = client_key
        self.keys: KeyProvider | None = new_key_provider(client_key) if enabled else None
        self.decrypted_hosts: set[str] = set()
        self.verified_sober_identity: tuple[str, str] | None = None

        # Connections in flight, cancelled when the proxy stops
        self.tasks: set[asyncio.Task[object]] = set()

    def switch_client(self, client_key: LinuxClientKey) -> bool:
        """Read secrets from another Linux client from the next connection on.

        Runs on the proxy's event loop. Open connections keep the provider
        they started with, while the old provider's pending scans stop so they
        cannot keep searching the previous client.
        """
        if self.keys is None or client_key not in LinuxClientKey:
            return False
        if self.client_key == client_key:
            return True
        previous = self.keys
        self.keys = new_key_provider(client_key)
        self.client_key = client_key
        self.verified_sober_identity = None
        self.decrypted_hosts.clear()
        previous.clear()
        return True

    def mark_decrypted(self, host: str) -> bool:
        """Record decrypted traffic for *host*, returning whether it is the first."""
        if (
            self.client_key is LinuxClientKey.SOBER
            and self.verified_sober_identity is None
            and os.name == 'posix'
        ) and (scope := linux_clients.sober_flatpak_session_identity()):
            self.verified_sober_identity = (SOBER_SESSION_IDENTITY, scope)
        if host in self.decrypted_hosts:
            return False
        self.decrypted_hosts.add(host)
        return True

    def clear(self) -> None:
        if self.keys is not None:
            self.keys.clear()
