"""Builders for proxy collaborators that tests attach to fake proxy masters."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

from fleasion.config.types import ProxyMode, UpstreamMode
from fleasion.proxy.options import RuntimeOptions
from fleasion.proxy.runtime.linux_client import LinuxClientSession
from fleasion.utils.linux.client_keys import LinuxClientKey

if TYPE_CHECKING:
    from fleasion.proxy.master import ProxyMaster
    from fleasion.utils.linux.client_registry import LinuxClientInstallation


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
    for name in _ADDONS:
        vars(proxy).setdefault(name, DisabledFeature())
    return proxy


def fake_config(**overrides: object) -> SimpleNamespace:
    """A config double with the defaults ProxyMaster sees from a fresh install."""
    settings: dict[str, object] = {
        'proxy_mode': ProxyMode.HOSTS,
        'proxy_features_enabled': True,
        'macos_rosemary_enabled': False,
        'custom_fflags_enabled': False,
        'clear_cache_on_launch': False,
        'settings': {},
        'upstream_transport_mode': UpstreamMode.AUTO,
        'upstream_http_connect_host': '',
        'upstream_http_connect_port': 0,
        'upstream_http_connect_username': '',
        'upstream_http_connect_password': '',
        'upstream_socks5_host': '',
        'upstream_socks5_port': 0,
        'upstream_socks5_username': '',
        'upstream_socks5_password': '',
        'vpn_compat_max_assetdelivery_connections': 0,
        'vpn_compat_max_cdn_connections': 0,
        'auto_replace_rules': [],
    }
    settings.update(overrides)

    # The real config normalises these to enum members, which identity checks rely on
    settings['proxy_mode'] = ProxyMode(settings['proxy_mode'])
    settings['upstream_transport_mode'] = UpstreamMode(settings['upstream_transport_mode'])
    return SimpleNamespace(**settings)
