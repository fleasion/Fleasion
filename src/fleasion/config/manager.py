"""Application settings, and the replacement configs they enable."""

from __future__ import annotations

import json
import sys
import threading
from contextlib import suppress
from copy import deepcopy
from typing import TYPE_CHECKING, Final, Literal

from fleasion.appearance import (
    DEFAULT_ACCENT,
    DEFAULT_COLOR_MODE,
    accent_name,
    appearance_style,
    color_mode,
)
from fleasion.utils.formats.json_types import (
    JsonObject,
    as_json_object,
    as_object_dict,
    as_object_list,
)
from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.utils.paths import CONFIG_DIR, CONFIG_FILE, CONFIGS_FOLDER
lazy from fleasion.localization import normalize_language
lazy from fleasion.utils.linux import client_registry as linux_clients

from . import fflags
from .json_files import inspect_config_file, load_json_file, write_json
from .migrations import SETTINGS_VERSION, VERSION_KEY, migrate
from .profiles import DEFAULT_CONFIG, ConfigProfiles, file_signature, is_valid_config_name
from .replacements import portable_local_path, resolve_local_path
from .types import ProxyDebugMode, ProxyMode, UpstreamMode
from .values import (
    bool_value,
    clamp,
    flag_value,
    json_list,
    json_object,
    parse_int,
    str_value,
    string_list,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
    from pathlib import Path

    from fleasion.appearance import AppearanceStyle, ColorMode
    from fleasion.utils.formats.json_types import JsonValue

    from .json_files import ConfigFileInspection
    from .replacements import FilteredReplacements
    from .types import FileSignature, ReplacementMaps, ReplacementRules, ReplacementsSignature

type ColumnTable = Literal['replacer', 'scraper', 'proxy_traffic', 'auto_replace_rules']

CUSTOM_FFLAG_SAVE_DEBOUNCE_SECONDS: Final = 0.5
"""How long FastFlag edits wait before they're written, so typing doesn't thrash the disk."""

_CUSTOM_FFLAG_NOTIFICATION_FIELDS: Final = (
    'custom_fflags_enabled',
    'custom_fflags',
    'custom_fflag_disabled',
    'custom_fflag_folders',
    'custom_fflag_disabled_folders',
)
"""Settings that change the FastFlags delivered to Roblox, and so notify listeners."""

_MACOS_AUTH_SOURCES: Final = (
    'manual',
    'Chrome',
    'Safari',
    'Firefox',
    'Brave',
    'Edge',
    'Chromium',
    'Opera',
    'Vivaldi',
)
"""Where macOS sign-in can come from, besides the empty automatic choice."""

_DEFAULT_CUSTOM_ACCENT: Final = '#a17dff'
"""Custom accent color before the user picks one."""


#
# Number ranges
#

_VOLUME: Final = (0, 100)
"""Audio volume, as a percentage."""

_PORT: Final = (0, 65535)
"""A TCP port, where 0 means unset."""

_ASSET_DELIVERY_CONNECTIONS: Final = (1, 128)
"""Concurrent connections to the asset delivery API."""

_CDN_CONNECTIONS: Final = (1, 256)
"""Concurrent connections to Roblox's CDN."""

_NOT_NEGATIVE: Final = (0, None)
"""Any whole number from zero up."""


#
# Validation for fields
#


def _language(value: object) -> str:
    return normalize_language(str_value(value, 'en'))


def _linux_client(value: object) -> str:
    """``auto`` or a key from the live Linux client registry."""
    key = str_value(value, 'auto').casefold()
    try:
        supported: Collection[str] = linux_clients.LINUX_CLIENTS_BY_KEY
    except ImportError, AttributeError:
        # Isolated config loading still works without the platform modules;
        # Sober is the compatibility implementation
        supported = {LinuxClientKey.SOBER}
    return key if key == 'auto' or key in supported else 'auto'


def _proxy_mode(value: object) -> ProxyMode:
    mode = str_value(value).lower()
    return ProxyMode(mode) if mode in ProxyMode else ProxyMode.ENV


def _upstream_mode(value: object) -> UpstreamMode:
    mode = str_value(value).lower()
    return UpstreamMode(mode) if mode in UpstreamMode else UpstreamMode.AUTO


def _fflag_browser_source(value: object) -> str:
    return 'client' if value == 'client' else 'public'


def _macos_auth_source(value: object) -> str:
    return value if isinstance(value, str) and value in _MACOS_AUTH_SOURCES else ''


def _subplace_blacklist_mode(value: object) -> str:
    return 'stall' if value == 'stall' else 'block'


def _username_spoofer(value: object) -> JsonObject:
    """The spoofer choices, each keeping the type of its default."""
    saved = as_object_dict(value) or {}
    defaults = as_json_object(DEFAULT_SETTINGS['username_spoofer']) or {}
    return {
        name: saved_value
        if isinstance(saved_value := saved.get(name), type(fallback))
        else fallback
        for name, fallback in defaults.items()
    }


def _json_objects(value: object) -> list[JsonObject]:
    """The JSON objects in a list, skipping anything else."""
    items = as_object_list(value) or []
    return [row for item in items if (row := as_json_object(item)) is not None]


def _profile_pictures(value: object) -> list[JsonObject]:
    """Profile Picture rows as ``{enabled, target, image_url}`` objects."""
    return [
        {
            'enabled': bool_value(row.get('enabled', True), default=True),
            'target': str_value(row.get('target')).strip(),
            'image_url': str_value(row.get('image_url')).strip(),
        }
        for row in _json_objects(value)
    ]


def _stored_profile_pictures(rows: Iterable[Mapping[str, object]]) -> JsonValue:
    return json_list(_profile_pictures([dict(row) for row in rows]))


def _bool_map(value: object) -> dict[str, bool]:
    row = as_json_object(value) or {}
    return {key: flag for key, flag in row.items() if isinstance(flag, bool)}


def _widths(value: object) -> dict[str, int]:
    """Positive column widths by column key."""
    row = as_json_object(value) or {}
    return {
        key: int(width)
        for key, width in row.items()
        if isinstance(width, int | float) and not isinstance(width, bool) and width > 0
    }


#
# Defaults
#

DEFAULT_SETTINGS: Final[JsonObject] = {
    VERSION_KEY: SETTINGS_VERSION,
    # Appearance
    'appearance_style': 'Glass',
    'color_mode': DEFAULT_COLOR_MODE,
    'accent_color': DEFAULT_ACCENT,
    'custom_accent_color': _DEFAULT_CUSTOM_ACCENT,
    'language': 'en',
    'always_on_top': False,
    'audio_volume': 70,
    'window_geometry': '',
    # Startup and exit
    'first_time_setup_complete': False,
    'open_dashboard_on_launch': True,
    'run_on_boot': True,
    'desktop_integration': True,
    'close_to_tray': True,
    'auto_delete_cache_on_exit': True,
    'clear_cache_on_launch': True,
    'close_env_proxy_roblox_on_exit': True,
    'multi_instance_launching': False,
    'time_wasted_seconds': 0,
    # Proxy
    'proxy_features_enabled': True,
    'proxy_mode': ProxyMode.ENV.value,
    'upstream_transport_mode': UpstreamMode.AUTO.value,
    'wire_preserving_passthrough': False,
    'upstream_http_connect_host': '',
    'upstream_http_connect_port': 0,
    'upstream_http_connect_username': '',
    'upstream_http_connect_password': '',
    'upstream_socks5_host': '',
    'upstream_socks5_port': 0,
    'upstream_socks5_username': '',
    'upstream_socks5_password': '',
    'vpn_compat_max_assetdelivery_connections': 16,
    'vpn_compat_max_cdn_connections': 32,
    'env_proxy_migration_v1_complete': False,
    'proxy_traffic_preserve': False,
    'auto_replace_rules': [],
    # Roblox files
    'strip_textures': False,
    'lock_roblox_files_read_only': False,
    'read_only_lock_migration_v1_complete': False,
    'skip_non_player_anim_replace': False,
    # Linux and macOS clients
    'linux_client': 'auto',
    'rosemary_app_path': '',
    'rosemary_binary_path': '',
    'rosemary_prefix_path': '',
    'macos_auth_source': '',
    # FastFlags
    'custom_fflags_enabled': False,
    'custom_fflags_warning_accepted': False,
    'custom_fflags': {},
    'custom_fflag_disabled': [],
    'custom_fflag_folders': {},
    'custom_fflag_disabled_folders': [],
    'custom_fflag_keybinds': {},
    'custom_fflag_folder_keybinds': {},
    'custom_fflag_actions': {},
    'linux_fflag_keybind_setup_prompted': False,
    'fflag_browser_source': 'public',
    # Dashboard
    'close_scraped_games_on_open': True,
    'close_scraped_games_menu_on_open': True,
    'close_viewer_on_replace': True,
    'show_replacer_notifications': True,
    'show_names': True,
    'show_creator_id': False,
    'export_naming': ['name', 'id'],
    'scraper_blacklist': [],
    'scraper_search_columns': [],
    'scraper_column_visibility': {
        'hash_name': True,
        'creator': False,
        'asset_id': True,
        'type': True,
        'size': True,
        'cached_at': True,
        'url': False,
    },
    'subplace_blacklist': [],
    'subplace_blacklist_mode': 'block',
    'profile_picture_entries': [],
    'username_spoofer': {
        'save_settings': False,
        'others_name': '',
        'others_apply_ingame': False,
        'others_verified': False,
        'self_name': '',
        'self_apply_ingame': False,
        'self_verified': False,
        'self_game_creator': False,
    },
    # Configs and table layouts
    'enabled_configs': [],
    'last_config': DEFAULT_CONFIG,
    'replacer_column_widths': {},
    'scraper_column_widths': {},
    'proxy_traffic_column_widths': {},
    'auto_replace_rules_column_widths': {},
}
"""Settings of a new install, and the fallback for any setting that's missing or invalid."""


#
# Errors
#


class SettingsLoadError(ValueError):
    """An existing settings file could not be loaded without losing user data."""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        super().__init__(f'{reason}: {path}')


class ConfigManager:
    """Application settings and the replacement configs they enable.

    Settings are declared below as typed fields. Assigning one saves the
    settings file at once, except FastFlag edits, which are debounced.
    """

    #
    # Appearance
    #

    @property
    def appearance_style(self) -> AppearanceStyle:
        """Glass or the plain Fusion style."""
        return appearance_style(self.settings.get('appearance_style'))

    @appearance_style.setter
    def appearance_style(self, value: AppearanceStyle) -> None:
        self.set_setting('appearance_style', appearance_style(value))

    @property
    def color_mode(self) -> ColorMode:
        """Light, dark or following the system."""
        return color_mode(self.settings.get('color_mode'))

    @color_mode.setter
    def color_mode(self, value: ColorMode) -> None:
        self.set_setting('color_mode', color_mode(value))

    @property
    def accent_color(self) -> str:
        """A named accent, or ``custom`` for ``custom_accent_color``."""
        return accent_name(self.settings.get('accent_color'))

    @accent_color.setter
    def accent_color(self, value: str) -> None:
        self.set_setting('accent_color', accent_name(value))

    @property
    def language(self) -> str:
        """A supported language code."""
        return _language(self.settings.get('language'))

    @language.setter
    def language(self, value: str) -> None:
        self.set_setting('language', _language(value))

    @property
    def always_on_top(self) -> bool:
        """Keep Fleasion's windows above others."""
        return self._flag('always_on_top')

    @always_on_top.setter
    def always_on_top(self, value: bool) -> None:
        self.set_setting('always_on_top', bool(value))

    @property
    def audio_volume(self) -> int:
        """Preview playback volume, from 0 to 100."""
        return self._number('audio_volume', _VOLUME)

    @audio_volume.setter
    def audio_volume(self, value: int) -> None:
        self.set_setting('audio_volume', clamp(int(value), *_VOLUME))

    @property
    def window_geometry(self) -> str:
        """The dashboard's saved geometry, as a hex string."""
        return self._text('window_geometry')

    @window_geometry.setter
    def window_geometry(self, value: str) -> None:
        self.set_setting('window_geometry', value)

    #
    # Startup and exit
    #

    @property
    def first_time_setup_complete(self) -> bool:
        """Whether the user finished onboarding."""
        return self._flag('first_time_setup_complete')

    @first_time_setup_complete.setter
    def first_time_setup_complete(self, value: bool) -> None:
        self.set_setting('first_time_setup_complete', bool(value))

    @property
    def open_dashboard_on_launch(self) -> bool:
        """Open the dashboard when Fleasion starts by hand."""
        return self._flag('open_dashboard_on_launch')

    @open_dashboard_on_launch.setter
    def open_dashboard_on_launch(self, value: bool) -> None:
        self.set_setting('open_dashboard_on_launch', bool(value))

    @property
    def run_on_boot(self) -> bool:
        """Start Fleasion when the user signs in."""
        return self._flag('run_on_boot')

    @run_on_boot.setter
    def run_on_boot(self, value: bool) -> None:
        self.set_setting('run_on_boot', bool(value))

    @property
    def desktop_integration(self) -> bool:
        """Show Fleasion in the app launcher."""
        return self._flag('desktop_integration')

    @desktop_integration.setter
    def desktop_integration(self, value: bool) -> None:
        self.set_setting('desktop_integration', bool(value))

    @property
    def close_to_tray(self) -> bool:
        """Closing the dashboard keeps Fleasion running in the tray."""
        return self._flag('close_to_tray')

    @close_to_tray.setter
    def close_to_tray(self, value: bool) -> None:
        self.set_setting('close_to_tray', bool(value))

    @property
    def auto_delete_cache_on_exit(self) -> bool:
        """Clear Roblox's cache when Roblox exits."""
        return self._flag('auto_delete_cache_on_exit')

    @auto_delete_cache_on_exit.setter
    def auto_delete_cache_on_exit(self, value: bool) -> None:
        self.set_setting('auto_delete_cache_on_exit', bool(value))

    @property
    def clear_cache_on_launch(self) -> bool:
        """Clear Roblox's cache when Fleasion starts."""
        return self._flag('clear_cache_on_launch')

    @clear_cache_on_launch.setter
    def clear_cache_on_launch(self, value: bool) -> None:
        self.set_setting('clear_cache_on_launch', bool(value))

    @property
    def close_env_proxy_roblox_on_exit(self) -> bool:
        """Close the Player Fleasion launched through the Env Proxy when Fleasion exits."""
        return self._flag('close_env_proxy_roblox_on_exit')

    @close_env_proxy_roblox_on_exit.setter
    def close_env_proxy_roblox_on_exit(self, value: bool) -> None:
        self.set_setting('close_env_proxy_roblox_on_exit', bool(value))

    @property
    def multi_instance_launching(self) -> bool:
        """Allow several Roblox Players at once."""
        return self._flag('multi_instance_launching')

    @multi_instance_launching.setter
    def multi_instance_launching(self, value: bool) -> None:
        self.set_setting('multi_instance_launching', bool(value))

    @property
    def time_wasted_seconds(self) -> int:
        """Total time spent in Roblox across sessions."""
        return self._number('time_wasted_seconds', _NOT_NEGATIVE)

    @time_wasted_seconds.setter
    def time_wasted_seconds(self, value: int) -> None:
        self.set_setting('time_wasted_seconds', clamp(int(value), *_NOT_NEGATIVE))

    #
    # Proxy
    #

    @property
    def proxy_mode(self) -> ProxyMode:
        """How Roblox traffic is routed into Fleasion's local proxy."""
        return _proxy_mode(self.settings.get('proxy_mode'))

    @proxy_mode.setter
    def proxy_mode(self, value: str) -> None:
        self.set_setting('proxy_mode', _proxy_mode(value))

    @property
    def upstream_transport_mode(self) -> UpstreamMode:
        """How the proxy reaches Roblox's servers."""
        return _upstream_mode(self.settings.get('upstream_transport_mode'))

    @upstream_transport_mode.setter
    def upstream_transport_mode(self, value: str) -> None:
        self.set_setting('upstream_transport_mode', _upstream_mode(value))

    @property
    def wire_preserving_passthrough(self) -> bool:
        """Forward untouched traffic byte for byte."""
        return self._flag('wire_preserving_passthrough')

    @wire_preserving_passthrough.setter
    def wire_preserving_passthrough(self, value: bool) -> None:
        self.set_setting('wire_preserving_passthrough', bool(value))

    @property
    def upstream_http_connect_host(self) -> str:
        """HTTP CONNECT proxy host."""
        return self._text('upstream_http_connect_host')

    @upstream_http_connect_host.setter
    def upstream_http_connect_host(self, value: str) -> None:
        self.set_setting('upstream_http_connect_host', value.strip())

    @property
    def upstream_http_connect_port(self) -> int:
        """HTTP CONNECT proxy port, or 0 when unset."""
        return self._number('upstream_http_connect_port', _PORT)

    @upstream_http_connect_port.setter
    def upstream_http_connect_port(self, value: int) -> None:
        self.set_setting('upstream_http_connect_port', clamp(int(value), *_PORT))

    @property
    def upstream_http_connect_username(self) -> str:
        """HTTP CONNECT proxy username."""
        return self._text('upstream_http_connect_username')

    @upstream_http_connect_username.setter
    def upstream_http_connect_username(self, value: str) -> None:
        self.set_setting('upstream_http_connect_username', value)

    @property
    def upstream_http_connect_password(self) -> str:
        """HTTP CONNECT proxy password."""
        return self._text('upstream_http_connect_password')

    @upstream_http_connect_password.setter
    def upstream_http_connect_password(self, value: str) -> None:
        self.set_setting('upstream_http_connect_password', value)

    @property
    def upstream_socks5_host(self) -> str:
        """SOCKS5 proxy host."""
        return self._text('upstream_socks5_host')

    @upstream_socks5_host.setter
    def upstream_socks5_host(self, value: str) -> None:
        self.set_setting('upstream_socks5_host', value.strip())

    @property
    def upstream_socks5_port(self) -> int:
        """SOCKS5 proxy port, or 0 when unset."""
        return self._number('upstream_socks5_port', _PORT)

    @upstream_socks5_port.setter
    def upstream_socks5_port(self, value: int) -> None:
        self.set_setting('upstream_socks5_port', clamp(int(value), *_PORT))

    @property
    def upstream_socks5_username(self) -> str:
        """SOCKS5 proxy username."""
        return self._text('upstream_socks5_username')

    @upstream_socks5_username.setter
    def upstream_socks5_username(self, value: str) -> None:
        self.set_setting('upstream_socks5_username', value)

    @property
    def upstream_socks5_password(self) -> str:
        """SOCKS5 proxy password."""
        return self._text('upstream_socks5_password')

    @upstream_socks5_password.setter
    def upstream_socks5_password(self, value: str) -> None:
        self.set_setting('upstream_socks5_password', value)

    @property
    def vpn_compat_max_assetdelivery_connections(self) -> int:
        """Most connections to the asset delivery API at once, for VPNs that limit them."""
        return self._number('vpn_compat_max_assetdelivery_connections', _ASSET_DELIVERY_CONNECTIONS)

    @vpn_compat_max_assetdelivery_connections.setter
    def vpn_compat_max_assetdelivery_connections(self, value: int) -> None:
        self.set_setting(
            'vpn_compat_max_assetdelivery_connections',
            clamp(int(value), *_ASSET_DELIVERY_CONNECTIONS),
        )

    @property
    def vpn_compat_max_cdn_connections(self) -> int:
        """Most connections to Roblox's CDN at once, for VPNs that limit them."""
        return self._number('vpn_compat_max_cdn_connections', _CDN_CONNECTIONS)

    @vpn_compat_max_cdn_connections.setter
    def vpn_compat_max_cdn_connections(self, value: int) -> None:
        self.set_setting('vpn_compat_max_cdn_connections', clamp(int(value), *_CDN_CONNECTIONS))

    @property
    def env_proxy_migration_v1_complete(self) -> bool:
        """Whether the one-time switch to the Env Proxy default has run."""
        return self._flag('env_proxy_migration_v1_complete')

    @env_proxy_migration_v1_complete.setter
    def env_proxy_migration_v1_complete(self, value: bool) -> None:
        self.set_setting('env_proxy_migration_v1_complete', bool(value))

    @property
    def proxy_traffic_preserve(self) -> bool:
        """Keep the traffic log across restarts."""
        return self._flag('proxy_traffic_preserve')

    @proxy_traffic_preserve.setter
    def proxy_traffic_preserve(self, value: bool) -> None:
        self.set_setting('proxy_traffic_preserve', bool(value))

    @property
    def auto_replace_rules(self) -> list[JsonObject]:
        """Rules the proxy applies to matching traffic, as stored objects."""
        return _json_objects(self.settings.get('auto_replace_rules'))

    @auto_replace_rules.setter
    def auto_replace_rules(self, value: Iterable[JsonValue]) -> None:
        self.set_setting('auto_replace_rules', json_list(value))

    #
    # Roblox files
    #

    @property
    def strip_textures(self) -> bool:
        """Serve blank textures in place of the real ones."""
        return self._flag('strip_textures')

    @strip_textures.setter
    def strip_textures(self, value: bool) -> None:
        self.set_setting('strip_textures', bool(value))

    @property
    def lock_roblox_files_read_only(self) -> bool:
        """Keep active modification targets read-only."""
        return self._flag('lock_roblox_files_read_only')

    @lock_roblox_files_read_only.setter
    def lock_roblox_files_read_only(self, value: bool) -> None:
        self.set_setting('lock_roblox_files_read_only', bool(value))

    @property
    def read_only_lock_migration_v1_complete(self) -> bool:
        """Whether the one-time read-only lock migration has run."""
        return self._flag('read_only_lock_migration_v1_complete')

    @read_only_lock_migration_v1_complete.setter
    def read_only_lock_migration_v1_complete(self, value: bool) -> None:
        self.set_setting('read_only_lock_migration_v1_complete', bool(value))

    @property
    def skip_non_player_anim_replace(self) -> bool:
        """Leave animations that aren't the player's alone."""
        return self._flag('skip_non_player_anim_replace')

    @skip_non_player_anim_replace.setter
    def skip_non_player_anim_replace(self, value: bool) -> None:
        self.set_setting('skip_non_player_anim_replace', bool(value))

    #
    # Linux and macOS clients
    #

    @property
    def linux_client(self) -> str:
        """Preferred registered Linux Roblox client."""
        return _linux_client(self.settings.get('linux_client'))

    @linux_client.setter
    def linux_client(self, value: str) -> None:
        self.set_setting('linux_client', _linux_client(value))

    @property
    def rosemary_app_path(self) -> str:
        """Custom macOS Roblox.app path on the Linux host."""
        return self._text('rosemary_app_path')

    @rosemary_app_path.setter
    def rosemary_app_path(self, value: str) -> None:
        self.set_setting('rosemary_app_path', value)

    @property
    def rosemary_binary_path(self) -> str:
        """Custom Rosemary executable path on the Linux host."""
        return self._text('rosemary_binary_path')

    @rosemary_binary_path.setter
    def rosemary_binary_path(self, value: str) -> None:
        self.set_setting('rosemary_binary_path', value)

    @property
    def rosemary_prefix_path(self) -> str:
        """Custom Rosemary guest prefix for cache and login discovery."""
        return self._text('rosemary_prefix_path')

    @rosemary_prefix_path.setter
    def rosemary_prefix_path(self, value: str) -> None:
        self.set_setting('rosemary_prefix_path', value)

    @property
    def macos_auth_source(self) -> str:
        """Where macOS sign-in comes from; empty picks automatically."""
        return _macos_auth_source(self.settings.get('macos_auth_source'))

    @macos_auth_source.setter
    def macos_auth_source(self, value: str) -> None:
        self.set_setting('macos_auth_source', _macos_auth_source(value))

    @property
    def macos_rosemary_notice_shown(self) -> bool:
        """Whether the Rosemary notice was shown once."""
        # Deliberately not in the defaults, so dormant builds never add the key
        return flag_value(self.settings.get('macos_rosemary_notice_shown'))

    @macos_rosemary_notice_shown.setter
    def macos_rosemary_notice_shown(self, value: bool) -> None:
        self.set_setting('macos_rosemary_notice_shown', bool(value))

    #
    # FastFlags
    #

    @property
    def custom_fflags_enabled(self) -> bool:
        """Whether remote ClientSettings responses receive custom overrides."""
        return self._flag('custom_fflags_enabled')

    @custom_fflags_enabled.setter
    def custom_fflags_enabled(self, value: bool) -> None:
        self.set_setting('custom_fflags_enabled', bool(value), debounce=True)

    @property
    def custom_fflags_warning_accepted(self) -> bool:
        """Whether the one-time custom FastFlag risk warning was accepted."""
        return self._flag('custom_fflags_warning_accepted')

    @custom_fflags_warning_accepted.setter
    def custom_fflags_warning_accepted(self, value: bool) -> None:
        self.set_setting('custom_fflags_warning_accepted', bool(value))

    @property
    def custom_fflags(self) -> dict[str, str]:
        """Custom FastFlag values by name."""
        return fflags.custom_fflags(self.settings.get('custom_fflags'))

    @custom_fflags.setter
    def custom_fflags(self, value: object) -> None:
        self.set_setting('custom_fflags', fflags.stored_custom_fflags(value), debounce=True)

    @property
    def custom_fflag_disabled(self) -> list[str]:
        """Custom FastFlags temporarily turned off."""
        return fflags.flag_names(self.settings.get('custom_fflag_disabled'))

    @custom_fflag_disabled.setter
    def custom_fflag_disabled(self, value: object) -> None:
        self.set_setting('custom_fflag_disabled', fflags.stored_flag_names(value), debounce=True)

    @property
    def custom_fflag_folders(self) -> dict[str, list[str]]:
        """FastFlag folder members by folder name."""
        return fflags.fflag_folders(self.settings.get('custom_fflag_folders'))

    @custom_fflag_folders.setter
    def custom_fflag_folders(self, value: object) -> None:
        self.set_setting('custom_fflag_folders', fflags.stored_fflag_folders(value), debounce=True)

    @property
    def custom_fflag_disabled_folders(self) -> list[str]:
        """FastFlag folders whose members are temporarily turned off."""
        return fflags.flag_names(self.settings.get('custom_fflag_disabled_folders'))

    @custom_fflag_disabled_folders.setter
    def custom_fflag_disabled_folders(self, value: object) -> None:
        self.set_setting(
            'custom_fflag_disabled_folders', fflags.stored_flag_names(value), debounce=True
        )

    @property
    def custom_fflag_keybinds(self) -> dict[str, fflags.Binding]:
        """Global hotkeys by FastFlag name."""
        return fflags.keybinds(self.settings.get('custom_fflag_keybinds'))

    @custom_fflag_keybinds.setter
    def custom_fflag_keybinds(self, value: object) -> None:
        self.set_setting('custom_fflag_keybinds', fflags.stored_keybinds(value))

    @property
    def custom_fflag_folder_keybinds(self) -> dict[str, fflags.Binding]:
        """Global hotkeys by FastFlag folder name."""
        return fflags.keybinds(self.settings.get('custom_fflag_folder_keybinds'))

    @custom_fflag_folder_keybinds.setter
    def custom_fflag_folder_keybinds(self, value: object) -> None:
        self.set_setting('custom_fflag_folder_keybinds', fflags.stored_keybinds(value))

    @property
    def custom_fflag_actions(self) -> dict[str, JsonObject]:
        """Named sets of FastFlag values, each with an optional global hotkey."""
        return fflags.fflag_actions(self.settings.get('custom_fflag_actions'))

    @custom_fflag_actions.setter
    def custom_fflag_actions(self, value: object) -> None:
        self.set_setting('custom_fflag_actions', fflags.stored_fflag_actions(value))

    @property
    def linux_fflag_keybind_setup_prompted(self) -> bool:
        """Whether the on-demand Linux hotkey permission setup was shown."""
        return self._flag('linux_fflag_keybind_setup_prompted')

    @linux_fflag_keybind_setup_prompted.setter
    def linux_fflag_keybind_setup_prompted(self, value: bool) -> None:
        self.set_setting('linux_fflag_keybind_setup_prompted', bool(value))

    @property
    def fflag_browser_source(self) -> str:
        """Last FastFlag browser source, independent of the current platform."""
        return _fflag_browser_source(self.settings.get('fflag_browser_source'))

    @fflag_browser_source.setter
    def fflag_browser_source(self, value: str) -> None:
        self.set_setting('fflag_browser_source', _fflag_browser_source(value))

    #
    # Dashboard
    #

    @property
    def close_scraped_games_on_open(self) -> bool:
        """Close Roblox when a scraped game is opened."""
        return self._flag('close_scraped_games_on_open')

    @close_scraped_games_on_open.setter
    def close_scraped_games_on_open(self, value: bool) -> None:
        self.set_setting('close_scraped_games_on_open', bool(value))

    @property
    def close_scraped_games_menu_on_open(self) -> bool:
        """Close the scraped games menu when a game is opened."""
        return self._flag('close_scraped_games_menu_on_open')

    @close_scraped_games_menu_on_open.setter
    def close_scraped_games_menu_on_open(self, value: bool) -> None:
        self.set_setting('close_scraped_games_menu_on_open', bool(value))

    @property
    def close_viewer_on_replace(self) -> bool:
        """Close the asset viewer after choosing a replacement."""
        return self._flag('close_viewer_on_replace')

    @close_viewer_on_replace.setter
    def close_viewer_on_replace(self, value: bool) -> None:
        self.set_setting('close_viewer_on_replace', bool(value))

    @property
    def show_replacer_notifications(self) -> bool:
        """Notify when a replacement is applied."""
        return self._flag('show_replacer_notifications')

    @show_replacer_notifications.setter
    def show_replacer_notifications(self, value: bool) -> None:
        self.set_setting('show_replacer_notifications', bool(value))

    @property
    def show_names(self) -> bool:
        """Show asset names in the scraper."""
        return self._flag('show_names')

    @show_names.setter
    def show_names(self, value: bool) -> None:
        self.set_setting('show_names', bool(value))

    @property
    def show_creator_id(self) -> bool:
        """Show creator IDs in the scraper."""
        return self._flag('show_creator_id')

    @show_creator_id.setter
    def show_creator_id(self, value: bool) -> None:
        self.set_setting('show_creator_id', bool(value))

    @property
    def export_naming(self) -> list[str]:
        """Parts of an exported file name: any of ``name``, ``id`` and ``hash``."""
        return self._texts('export_naming')

    @export_naming.setter
    def export_naming(self, value: Iterable[str]) -> None:
        self.set_setting('export_naming', json_list(value))

    @property
    def scraper_blacklist(self) -> list[str]:
        """Asset types the scraper ignores."""
        return self._texts('scraper_blacklist')

    @scraper_blacklist.setter
    def scraper_blacklist(self, value: Iterable[str]) -> None:
        self.set_setting('scraper_blacklist', json_list(value))

    @property
    def scraper_search_columns(self) -> list[str]:
        """Columns the scraper searches; empty means its default columns."""
        return self._texts('scraper_search_columns')

    @scraper_search_columns.setter
    def scraper_search_columns(self, value: Iterable[str]) -> None:
        self.set_setting('scraper_search_columns', json_list(value))

    @property
    def scraper_column_visibility(self) -> dict[str, bool]:
        """Which scraper columns are shown, by column key."""
        return _bool_map(self.settings.get('scraper_column_visibility'))

    @scraper_column_visibility.setter
    def scraper_column_visibility(self, value: Mapping[str, bool]) -> None:
        self.set_setting('scraper_column_visibility', json_object(value))

    @property
    def subplace_blacklist(self) -> list[str]:
        """Subplaces the joiner refuses to enter."""
        return self._texts('subplace_blacklist')

    @subplace_blacklist.setter
    def subplace_blacklist(self, value: Iterable[str]) -> None:
        self.set_setting('subplace_blacklist', json_list(value))

    @property
    def subplace_blacklist_mode(self) -> str:
        """Whether blacklisted subplaces are blocked or stalled."""
        return _subplace_blacklist_mode(self.settings.get('subplace_blacklist_mode'))

    @subplace_blacklist_mode.setter
    def subplace_blacklist_mode(self, value: str) -> None:
        self.set_setting('subplace_blacklist_mode', _subplace_blacklist_mode(value))

    @property
    def profile_picture_entries(self) -> list[JsonObject]:
        """Profile Picture rows: ``{enabled, target, image_url}`` objects."""
        return _profile_pictures(self.settings.get('profile_picture_entries'))

    @profile_picture_entries.setter
    def profile_picture_entries(self, value: Iterable[Mapping[str, object]]) -> None:
        self.set_setting('profile_picture_entries', _stored_profile_pictures(value))

    @property
    def username_spoofer(self) -> JsonObject:
        """Username spoofer choices, kept only when ``save_settings`` is on."""
        return _username_spoofer(self.settings.get('username_spoofer'))

    @username_spoofer.setter
    def username_spoofer(self, value: object) -> None:
        self.set_setting('username_spoofer', _username_spoofer(value))

    #
    # Lifecycle
    #

    def __init__(self) -> None:
        self._lock = threading.RLock()

        # Bind the paths now: deferred Qt callbacks must not follow module
        # globals that another test or application changes later
        self._config_dir = CONFIG_DIR
        self._config_file = CONFIG_FILE
        self._profiles = ConfigProfiles(CONFIGS_FOLDER, self._lock)

        # Runtime-only diagnostics from the command line, never saved
        self.proxy_debug = False
        self.proxy_debug_mode = ProxyDebugMode.FULL

        self._settings_migrated = False
        self.settings = self._load_settings()

        # FastFlag listeners and the debounced save behind them
        self._custom_fflag_listeners: set[Callable[[], None]] = set()
        self._notified_custom_fflag_signature = self._custom_fflag_signature()
        self._pending_custom_fflag_save: threading.Timer | None = None
        self._pending_custom_fflag_save_revision = 0
        self._last_written_settings_signature = file_signature(self._config_file)

        # Keep upgraded settings, so migrations never run twice. If this write
        # fails, the next saved change writes them instead
        if self._settings_migrated:
            with self._lock, suppress(OSError):
                self._write_settings_locked()

        self._profiles.ensure_default()
        self.reconcile_configs(save=False)

        # Dormant macOS builds must not reactivate a prior Rosemary beta opt-in
        if sys.platform == 'darwin' and not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            if self.settings.get('macos_rosemary_enabled') is True:
                self.set_setting('macos_rosemary_enabled', value=False)
            if self.settings.get('proxy_features_enabled') is not False:
                self.set_setting('proxy_features_enabled', value=False)

    def _load_settings(self) -> JsonObject:
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._profiles.folder.mkdir(parents=True, exist_ok=True)
        if not self._config_file.exists():
            return deepcopy(DEFAULT_SETTINGS)
        try:
            loaded = as_json_object(load_json_file(self._config_file))
        except (json.JSONDecodeError, OSError, TypeError, UnicodeDecodeError) as exc:
            raise SettingsLoadError(
                self._config_file, 'Could not read existing Fleasion settings'
            ) from exc
        if loaded is None:
            raise SettingsLoadError(
                self._config_file, 'Existing Fleasion settings are not a JSON object'
            )
        return self._settings_from_loaded(loaded)

    def _settings_from_loaded(self, loaded: JsonObject) -> JsonObject:
        # Very old builds kept the configs inside the settings file
        if 'configs' in loaded:
            self._profiles.write_legacy_configs(as_json_object(loaded['configs']) or {})
            return {
                **deepcopy(DEFAULT_SETTINGS),
                'strip_textures': loaded.get('strip_textures', False),
                'enabled_configs': [],
                'last_config': loaded.get('active_config', DEFAULT_CONFIG),
            }

        # Upgrade before adding defaults so existing choices take precedence
        self._settings_migrated = migrate(loaded)
        return {**deepcopy(DEFAULT_SETTINGS), **loaded}

    @staticmethod
    def reset_invalid_settings(path: Path) -> None:
        """Replace settings with defaults only after an explicit reset decision."""
        write_json(path, deepcopy(DEFAULT_SETTINGS))

    #
    # Saving
    #

    def set_setting(self, key: str, value: JsonValue, *, debounce: bool = False) -> None:
        """Store one setting and save, or save shortly for rapid FastFlag edits."""
        if debounce:
            self._schedule_custom_fflag_save(key, value)
            return
        with self._lock:
            self.settings[key] = value
            self._save_settings()

    def save(self) -> None:
        """Save settings, including any pending FastFlag edits."""
        self._save_settings()

    def _flag(self, key: str) -> bool:
        return flag_value(self.settings.get(key), default=DEFAULT_SETTINGS[key] is True)

    def _number(self, key: str, limits: tuple[int, int | None]) -> int:
        stored = self.settings.get(key)
        fallback = parse_int(DEFAULT_SETTINGS[key])
        number = fallback if isinstance(stored, bool) else parse_int(stored, fallback)
        return clamp(number, *limits)

    def _text(self, key: str) -> str:
        return str_value(self.settings.get(key), str_value(DEFAULT_SETTINGS[key]))

    def _texts(self, key: str) -> list[str]:
        return string_list(self.settings.get(key), tuple(string_list(DEFAULT_SETTINGS[key])))

    @property
    def last_written_settings_signature(self) -> FileSignature:
        """Stat signature of the last settings file this manager wrote."""
        with self._lock:
            return self._last_written_settings_signature

    def _write_settings_locked(self) -> None:
        self._config_dir.mkdir(parents=True, exist_ok=True)
        write_json(self._config_file, self.settings)
        self._last_written_settings_signature = file_signature(self._config_file)

    def _save_settings(self) -> None:
        with self._lock:
            self._cancel_pending_custom_fflag_save_locked()
            self._write_settings_locked()
            listeners = self._notify_custom_fflag_change_locked()
        for listener in listeners:
            listener()

    #
    # FastFlag listeners
    #

    def _custom_fflag_signature(self) -> str:
        """Identify settings that change the delivered FastFlag set."""
        return json.dumps(
            [self.settings.get(name) for name in _CUSTOM_FFLAG_NOTIFICATION_FIELDS],
            sort_keys=True,
        )

    def subscribe_custom_fflag_changes(self, listener: Callable[[], None]) -> None:
        """Hear about FastFlag changes as soon as they're made, before they're saved."""
        with self._lock:
            self._custom_fflag_listeners.add(listener)

    def unsubscribe_custom_fflag_changes(self, listener: Callable[[], None]) -> None:
        with self._lock:
            self._custom_fflag_listeners.discard(listener)

    @property
    def has_pending_custom_fflag_save(self) -> bool:
        """Whether a FastFlag edit is waiting for its debounced write."""
        with self._lock:
            return self._pending_custom_fflag_save is not None

    def flush_pending_custom_fflag_save(self) -> None:
        """Write pending FastFlag edits now, as on a normal exit."""
        with self._lock:
            if self._pending_custom_fflag_save is None:
                return
            self._cancel_pending_custom_fflag_save_locked()
            self._write_settings_locked()

    def _cancel_pending_custom_fflag_save_locked(self) -> None:
        self._pending_custom_fflag_save_revision += 1
        if timer := self._pending_custom_fflag_save:
            timer.cancel()
            self._pending_custom_fflag_save = None

    def _debounced_custom_fflag_save(self, revision: int) -> None:
        with self._lock:
            if revision != self._pending_custom_fflag_save_revision:
                return
            self._pending_custom_fflag_save = None
            self._write_settings_locked()

    def _notify_custom_fflag_change_locked(self) -> tuple[Callable[[], None], ...]:
        signature = self._custom_fflag_signature()
        if signature == self._notified_custom_fflag_signature:
            return ()
        self._notified_custom_fflag_signature = signature
        return tuple(self._custom_fflag_listeners)

    def _schedule_custom_fflag_save(self, key: str, value: JsonValue) -> None:
        """Publish a change to listeners now and write it after the debounce."""
        with self._lock:
            self.settings[key] = value
            listeners = self._notify_custom_fflag_change_locked()
            self._cancel_pending_custom_fflag_save_locked()
            timer = threading.Timer(
                CUSTOM_FFLAG_SAVE_DEBOUNCE_SECONDS,
                self._debounced_custom_fflag_save,
                args=(self._pending_custom_fflag_save_revision,),
            )
            timer.daemon = True
            self._pending_custom_fflag_save = timer
            timer.start()
        for listener in listeners:
            listener()

    #
    # Settings with platform rules
    #

    @property
    def proxy_features_enabled(self) -> bool:
        """The user's proxy preference; always off on macOS builds without Rosemary."""
        if sys.platform == 'darwin' and not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            return False
        return self._flag('proxy_features_enabled')

    @proxy_features_enabled.setter
    def proxy_features_enabled(self, value: bool) -> None:
        available = sys.platform != 'darwin' or macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
        self.set_setting('proxy_features_enabled', value and available)

    @property
    def macos_rosemary_enabled(self) -> bool:
        """Whether the user opted into Fleasion-managed Rosemary on macOS."""
        # Deliberately not in the defaults, so dormant builds never add the key
        stored = self.settings.get('macos_rosemary_enabled')
        return macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE and flag_value(stored)

    @macos_rosemary_enabled.setter
    def macos_rosemary_enabled(self, value: bool) -> None:
        available = macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
        self.set_setting('macos_rosemary_enabled', value and available)

    @property
    def custom_accent_color(self) -> str:
        """The ``#rrggbb`` color behind the custom accent."""
        resolved = accent_name(self.settings.get('custom_accent_color'))
        return resolved if resolved.startswith('#') else _DEFAULT_CUSTOM_ACCENT

    @custom_accent_color.setter
    def custom_accent_color(self, value: str) -> None:
        # Anything but a color leaves the saved one alone
        if (resolved := accent_name(value)).startswith('#'):
            self.set_setting('custom_accent_color', resolved)

    #
    # Column widths
    #

    def column_widths(self, table: ColumnTable) -> dict[str, int]:
        """Saved widths of a table's columns, by column key."""
        return _widths(self.settings.get(f'{table}_column_widths'))

    def set_column_widths(self, table: ColumnTable, widths: Mapping[str, int]) -> None:
        self.set_setting(f'{table}_column_widths', json_object(_widths(dict(widths))))

    #
    # Export naming
    #

    def is_export_naming_enabled(self, option: str) -> bool:
        return option in self.export_naming

    def toggle_export_naming(self, option: str) -> bool:
        """Toggle an export naming option and return its new state."""
        options = self.export_naming
        enabled = option not in options
        self.export_naming = [*options, option] if enabled else [o for o in options if o != option]
        return enabled

    #
    # Configs
    #

    @property
    def configs_folder(self) -> Path:
        """The folder this manager reads configs from."""
        return self._profiles.folder

    @property
    def config_names(self) -> list[str]:
        return self._profiles.names()

    @staticmethod
    def is_valid_config_name(name: str) -> bool:
        """Whether ``name`` is safe to use as a Windows file name."""
        return is_valid_config_name(name)

    @property
    def enabled_configs(self) -> list[str]:
        """Enabled configs in priority order, skipping any that no longer exist."""
        names = set(self.config_names)
        return [name for name in string_list(self.settings.get('enabled_configs')) if name in names]

    @enabled_configs.setter
    def enabled_configs(self, value: Iterable[str]) -> None:
        self._profiles.invalidate_replacements()
        self.set_setting('enabled_configs', json_list(value))

    def is_config_enabled(self, name: str) -> bool:
        return name in self.enabled_configs

    def set_config_enabled(self, name: str, enabled: bool) -> None:
        if name not in self.config_names:
            self.reconcile_configs()
            return
        configs = self.enabled_configs
        if enabled and name not in configs:
            configs.append(name)
        elif not enabled and name in configs:
            configs.remove(name)
        self.enabled_configs = configs

    def toggle_config_enabled(self, name: str) -> bool:
        """Toggle a config and return its new state."""
        enabled = name in self.config_names and not self.is_config_enabled(name)
        self.set_config_enabled(name, enabled)
        return enabled

    @property
    def last_config(self) -> str:
        """The config the dashboard last showed, or the first one if it's gone."""
        names = self.config_names
        stored = str_value(self.settings.get('last_config'), DEFAULT_CONFIG)
        return stored if stored in names else next(iter(names), DEFAULT_CONFIG)

    @last_config.setter
    def last_config(self, value: str) -> None:
        self.settings['last_config'] = value
        self.reconcile_configs(save=False)
        self.save()

    def reconcile_configs(self, save: bool = True) -> bool:
        """Drop enabled and last configs whose files are gone; return whether anything changed."""
        self._profiles.ensure_default()
        names = self.config_names
        changed = False

        enabled = string_list(self.settings.get('enabled_configs'))
        if (kept := [name for name in enabled if name in names]) != enabled:
            self.settings['enabled_configs'] = json_list(kept)
            changed = True

        if str_value(self.settings.get('last_config'), DEFAULT_CONFIG) not in names:
            self.settings['last_config'] = next(iter(names), DEFAULT_CONFIG)
            changed = True

        if changed and save:
            self.save()
        return changed

    def refresh_config_names(self) -> None:
        """Pick up configs added or removed outside Fleasion."""
        self.reconcile_configs()

    def create_config(self, name: str) -> bool:
        if name in self.config_names or not is_valid_config_name(name):
            return False
        self._profiles.save(name, {'replacement_rules': []})
        return True

    def duplicate_config(self, name: str, new_name: str) -> bool:
        names = self.config_names
        if name not in names or new_name in names or not is_valid_config_name(new_name):
            return False
        self._profiles.save(new_name, deepcopy(self._profiles.load(name)))
        return True

    def delete_config(self, name: str) -> bool:
        """Delete a config, unless it's the last one."""
        names = self.config_names
        if name not in names or len(names) <= 1:
            return False
        try:
            self._profiles.delete(name)
        except OSError:
            return False
        self.reconcile_configs()
        return True

    def rename_config(self, old_name: str, new_name: str) -> bool:
        names = self.config_names
        if old_name not in names or new_name in names or not is_valid_config_name(new_name):
            return False
        try:
            self._profiles.rename(old_name, new_name)
        except OSError:
            return False

        # The renamed config keeps its place and stays shown if it was
        enabled = string_list(self.settings.get('enabled_configs'))
        self.settings['enabled_configs'] = json_list(
            new_name if name == old_name else name for name in enabled
        )
        if self.settings.get('last_config') == old_name:
            self.settings['last_config'] = new_name
        self._profiles.invalidate_replacements()
        self.save()
        return True

    def inspect_config_file(self, path: Path) -> ConfigFileInspection:
        """Inspect an external file without changing it or requiring a .json suffix."""
        return inspect_config_file(path)

    def import_config_file(self, path: Path) -> Path:
        """Adopt an inspected external config into the configs folder."""
        return self._profiles.import_file(path)

    #
    # Rules and replacements
    #

    def get_replacement_rules(self, config_name: str) -> ReplacementRules:
        return self._profiles.rules(config_name)

    def set_replacement_rules(self, config_name: str, rules: ReplacementRules) -> None:
        self._profiles.set_rules(config_name, rules)

    @property
    def replacement_rules(self) -> ReplacementRules:
        """Rules of the config the dashboard shows."""
        return self.get_replacement_rules(self.last_config)

    @replacement_rules.setter
    def replacement_rules(self, value: ReplacementRules) -> None:
        self.set_replacement_rules(self.last_config, value)

    def iter_enabled_rules(self) -> Iterator[tuple[str, int, JsonObject]]:
        """Yield ``(config_name, enabled_order, rule)`` for enabled configs.

        Configs come in enabled order, so a later one overrides an earlier one
        for the same asset, as in :meth:`get_all_replacements`.
        """
        for order, name in enumerate(self.enabled_configs):
            for rule in self._profiles.enabled_rules(name):
                yield name, order, rule

    def enabled_configs_signature(self) -> ReplacementsSignature:
        """Changes whenever an enabled config is toggled or edited on disk."""
        return self._profiles.signature(self.enabled_configs)

    @property
    def replacements_generation(self) -> int:
        """Bumped whenever in-flight proxy routes may be out of date."""
        return self._profiles.generation

    def invalidate_replacements_cache(self) -> None:
        """Rebuild the maps after an asset changed outside Fleasion."""
        self._profiles.invalidate_replacements()

    def get_all_replacements(self) -> ReplacementMaps:
        """The proxy's unconditional maps from every enabled config.

        Returns
        -------
        tuple
            - replacements: asset IDs or types mapped to replacement IDs
            - removals: asset IDs or types to remove entirely
            - cdn_replacements: asset IDs or types mapped to CDN URLs
            - local_replacements: asset IDs or types mapped to local file paths
        """
        maps, _filtered = self._profiles.compiled(tuple(self.enabled_configs))
        return maps

    def get_filtered_replacements(self) -> FilteredReplacements:
        """Local and CDN routes that carry filters, by asset ID or type key, in rule order.

        These stay out of ``get_all_replacements`` because whether they apply
        depends on the original asset's bytes.
        """
        _maps, filtered = self._profiles.compiled(tuple(self.enabled_configs))
        return filtered

    def resolve_local_path(self, value: str | Path) -> Path:
        """The file a rule's local path points at, preferring the configs folder."""
        return resolve_local_path(value, self._profiles.folder)

    def portable_local_path(self, path: str | Path) -> str:
        """How to store a chosen file, portably when it's inside the configs folder."""
        return portable_local_path(path, self._profiles.folder)
