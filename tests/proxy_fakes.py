"""Builders for proxy collaborators that tests attach to fake proxy masters."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.proxy.runtime.ca_guard import RobloxCaGuard
from fleasion.proxy.runtime.event_loop import WindowsLoopFallback
from fleasion.proxy.runtime.linux_client import LinuxClientSession
from fleasion.proxy.system.hosts_watchdog import Heartbeat

if TYPE_CHECKING:
    from fleasion.proxy.master import ProxyMaster
    from fleasion.utils.linux_clients import LinuxClientInstallation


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
    session.key = key if key is not None else session.key
    session.env_proxy_override_key = env_proxy_override_key
    session.hosts_keylog_active = hosts_keylog_active
    session.native_keylog_armed = native_keylog_armed
    return session


def attach_runtime(proxy: ProxyMaster) -> ProxyMaster:
    """Give a ``ProxyMaster.__new__`` double the collaborators ``__init__`` builds."""
    vars(proxy).update(
        linux_client=LinuxClientSession(None),
        _loop_fallback=WindowsLoopFallback(),
        _heartbeat=Heartbeat(),
        ca_guard=RobloxCaGuard(
            proxy._use_splice_transport,  # pyright: ignore[reportPrivateUsage]
            lambda: None,
        ),
    )
    return proxy
