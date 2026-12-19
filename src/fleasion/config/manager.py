"""Application settings, and the replacement configs they enable.

``ConfigManager`` is being retired. Its settings now live in the
``Settings``, ``Layout`` and ``AppState`` models that ``SettingsFile`` loads
and saves, and its properties pass straight through to them until each
caller takes the models directly.
"""

from __future__ import annotations

import sys
import threading
from copy import deepcopy
from typing import TYPE_CHECKING, Literal

from fleasion.appearance import accent_name
from fleasion.utils.formats.json_types import as_json_object
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.utils.paths import CONFIG_FILE, CONFIGS_FOLDER

from . import fflags
from .json_files import inspect_config_file
from .profiles import DEFAULT_CONFIG, ConfigProfiles, is_valid_config_name
from .replacements import portable_local_path, resolve_local_path
from .settings import MACOS_AUTH_SOURCES, ProfilePicture, SpooferChoices, one_of, replaced
from .settings_file import SettingsFile, read_settings
from .types import ProxyDebugMode, ProxyMode, UpstreamMode

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path

    from psygnal import SignalInstance

    from fleasion.appearance import AppearanceStyle, ColorMode
    from fleasion.utils.formats.json_types import JsonObject

    from .json_files import ConfigFileInspection
    from .replacements import FilteredReplacements
    from .types import FileSignature, ReplacementMaps, ReplacementRules, ReplacementsSignature

type ColumnTable = Literal['replacer', 'scraper', 'proxy_traffic', 'auto_replace_rules']


def _proxy_mode(value: str) -> ProxyMode:
    return ProxyMode(value.lower()) if value.lower() in ProxyMode else ProxyMode.ENV


def _upstream_mode(value: str) -> UpstreamMode:
    return UpstreamMode(value.lower()) if value.lower() in UpstreamMode else UpstreamMode.AUTO


def _legacy_settings(stored: JsonObject) -> JsonObject:
    """The settings very old builds kept beside their configs in one file."""
    return {
        'strip_textures': stored.get('strip_textures', False),
        'last_config': stored.get('active_config', DEFAULT_CONFIG),
    }


class ConfigManager:
    """Application settings and the replacement configs they enable.

    Attributes
    ----------
    settings : Settings
        The user's preferences.
    layout : Layout
        How windows and tables were last arranged.
    state : AppState
        What Fleasion has already done or shown on this machine.
    """

    #
    # Lifecycle
    #

    def __init__(self) -> None:
        # Bind the paths now: deferred Qt callbacks must not follow module
        # globals that another test or application changes later
        self._profiles = ConfigProfiles(CONFIGS_FOLDER, threading.RLock())
        self._profiles.folder.mkdir(parents=True, exist_ok=True)

        # Runtime-only diagnostics from the command line, never saved
        self.proxy_debug = False
        self.proxy_debug_mode = ProxyDebugMode.FULL

        # Very old builds kept the configs inside the settings file
        stored = read_settings(CONFIG_FILE)
        if 'configs' in stored:
            self._profiles.write_legacy_configs(as_json_object(stored['configs']) or {})
            stored = _legacy_settings(stored)

        self.file = SettingsFile(CONFIG_FILE, stored)
        self.settings = self.file.settings
        self.layout = self.file.layout
        self.state = self.file.state

        self._profiles.ensure_default()
        self.reconcile_configs()

        # Builds without Rosemary withdraw an earlier beta opt-in for good, so a
        # later build doesn't quietly turn it back on
        if sys.platform == 'darwin' and not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            withdrawn = self.settings.macos_rosemary_enabled or self.settings.proxy_features_enabled
            self.settings.macos_rosemary_enabled = False
            self.settings.proxy_features_enabled = False
            if withdrawn:
                self.file.flush()

    @staticmethod
    def reset_invalid_settings(path: Path) -> None:
        """Replace settings with defaults only after an explicit reset decision."""
        SettingsFile(path, stored={}).flush()

    def save(self) -> None:
        """Write the settings now."""
        self.file.flush()

    @property
    def last_written_settings_signature(self) -> FileSignature:
        """Stat signature of the last settings file this manager wrote."""
        return self.file.last_written_signature

    @property
    def has_pending_custom_fflag_save(self) -> bool:
        """Whether a change is waiting to be written."""
        return self.file.has_pending_save

    def flush_pending_custom_fflag_save(self) -> None:
        """Write a pending change now, as on a normal exit."""
        if self.file.has_pending_save:
            self.file.flush()

    #
    # FastFlag listeners
    #

    def subscribe_custom_fflag_changes(self, listener: Callable[[], None]) -> None:
        """Hear about changes to the delivered FastFlags as soon as they're made."""
        for signal in self._custom_fflag_signals():
            signal.connect(listener)

    def unsubscribe_custom_fflag_changes(self, listener: Callable[[], None]) -> None:
        for signal in self._custom_fflag_signals():
            # psygnal annotates the slot as a bare Callable
            signal.disconnect(listener, missing_ok=True)  # pyright: ignore[reportUnknownMemberType]

    def _custom_fflag_signals(self) -> tuple[SignalInstance, ...]:
        events = self.settings.events
        return (
            events.custom_fflags_enabled,
            events.custom_fflags,
            events.custom_fflag_disabled,
            events.custom_fflag_folders,
            events.custom_fflag_disabled_folders,
        )

    #
    # Appearance
    #

    @property
    def appearance_style(self) -> AppearanceStyle:
        return self.settings.appearance_style

    @appearance_style.setter
    def appearance_style(self, value: AppearanceStyle) -> None:
        self.settings.appearance_style = value

    @property
    def color_mode(self) -> ColorMode:
        return self.settings.color_mode

    @color_mode.setter
    def color_mode(self, value: ColorMode) -> None:
        self.settings.color_mode = value

    @property
    def accent_color(self) -> str:
        return self.settings.accent_color

    @accent_color.setter
    def accent_color(self, value: str) -> None:
        self.settings.accent_color = value

    @property
    def language(self) -> str:
        return self.settings.language

    @language.setter
    def language(self, value: str) -> None:
        self.settings.language = value

    @property
    def always_on_top(self) -> bool:
        return self.settings.always_on_top

    @always_on_top.setter
    def always_on_top(self, value: bool) -> None:
        self.settings.always_on_top = value

    @property
    def audio_volume(self) -> int:
        return self.settings.audio_volume

    @audio_volume.setter
    def audio_volume(self, value: int) -> None:
        self.settings.audio_volume = value

    #
    # Startup and exit
    #

    @property
    def open_dashboard_on_launch(self) -> bool:
        return self.settings.open_dashboard_on_launch

    @open_dashboard_on_launch.setter
    def open_dashboard_on_launch(self, value: bool) -> None:
        self.settings.open_dashboard_on_launch = value

    @property
    def run_on_boot(self) -> bool:
        return self.settings.run_on_boot

    @run_on_boot.setter
    def run_on_boot(self, value: bool) -> None:
        self.settings.run_on_boot = value

    @property
    def desktop_integration(self) -> bool:
        return self.settings.desktop_integration

    @desktop_integration.setter
    def desktop_integration(self, value: bool) -> None:
        self.settings.desktop_integration = value

    @property
    def close_to_tray(self) -> bool:
        return self.settings.close_to_tray

    @close_to_tray.setter
    def close_to_tray(self, value: bool) -> None:
        self.settings.close_to_tray = value

    @property
    def auto_delete_cache_on_exit(self) -> bool:
        return self.settings.auto_delete_cache_on_exit

    @auto_delete_cache_on_exit.setter
    def auto_delete_cache_on_exit(self, value: bool) -> None:
        self.settings.auto_delete_cache_on_exit = value

    @property
    def clear_cache_on_launch(self) -> bool:
        return self.settings.clear_cache_on_launch

    @clear_cache_on_launch.setter
    def clear_cache_on_launch(self, value: bool) -> None:
        self.settings.clear_cache_on_launch = value

    @property
    def close_env_proxy_roblox_on_exit(self) -> bool:
        return self.settings.close_env_proxy_roblox_on_exit

    @close_env_proxy_roblox_on_exit.setter
    def close_env_proxy_roblox_on_exit(self, value: bool) -> None:
        self.settings.close_env_proxy_roblox_on_exit = value

    @property
    def multi_instance_launching(self) -> bool:
        return self.settings.multi_instance_launching

    @multi_instance_launching.setter
    def multi_instance_launching(self, value: bool) -> None:
        self.settings.multi_instance_launching = value

    #
    # Proxy
    #

    @property
    def proxy_mode(self) -> ProxyMode:
        return self.settings.proxy_mode

    @proxy_mode.setter
    def proxy_mode(self, value: str) -> None:
        self.settings.proxy_mode = _proxy_mode(value)

    @property
    def upstream_transport_mode(self) -> UpstreamMode:
        return self.settings.upstream_transport_mode

    @upstream_transport_mode.setter
    def upstream_transport_mode(self, value: str) -> None:
        self.settings.upstream_transport_mode = _upstream_mode(value)

    @property
    def wire_preserving_passthrough(self) -> bool:
        return self.settings.wire_preserving_passthrough

    @wire_preserving_passthrough.setter
    def wire_preserving_passthrough(self, value: bool) -> None:
        self.settings.wire_preserving_passthrough = value

    @property
    def vpn_compat_max_assetdelivery_connections(self) -> int:
        return self.settings.vpn_compat_max_assetdelivery_connections

    @vpn_compat_max_assetdelivery_connections.setter
    def vpn_compat_max_assetdelivery_connections(self, value: int) -> None:
        self.settings.vpn_compat_max_assetdelivery_connections = value

    @property
    def vpn_compat_max_cdn_connections(self) -> int:
        return self.settings.vpn_compat_max_cdn_connections

    @vpn_compat_max_cdn_connections.setter
    def vpn_compat_max_cdn_connections(self, value: int) -> None:
        self.settings.vpn_compat_max_cdn_connections = value

    @property
    def proxy_traffic_preserve(self) -> bool:
        return self.settings.proxy_traffic_preserve

    @proxy_traffic_preserve.setter
    def proxy_traffic_preserve(self, value: bool) -> None:
        self.settings.proxy_traffic_preserve = value

    @property
    def auto_replace_rules(self) -> list[dict[str, str | bool]]:
        return list(self.settings.auto_replace_rules)

    @auto_replace_rules.setter
    def auto_replace_rules(self, value: Iterable[dict[str, str | bool]]) -> None:
        self.settings.auto_replace_rules = list(value)

    #
    # Roblox files
    #

    @property
    def strip_textures(self) -> bool:
        return self.settings.strip_textures

    @strip_textures.setter
    def strip_textures(self, value: bool) -> None:
        self.settings.strip_textures = value

    @property
    def lock_roblox_files_read_only(self) -> bool:
        return self.settings.lock_roblox_files_read_only

    @lock_roblox_files_read_only.setter
    def lock_roblox_files_read_only(self, value: bool) -> None:
        self.settings.lock_roblox_files_read_only = value

    @property
    def skip_non_player_anim_replace(self) -> bool:
        return self.settings.skip_non_player_anim_replace

    @skip_non_player_anim_replace.setter
    def skip_non_player_anim_replace(self, value: bool) -> None:
        self.settings.skip_non_player_anim_replace = value

    #
    # Linux and macOS clients
    #

    @property
    def linux_client(self) -> str:
        return self.settings.linux_client

    @linux_client.setter
    def linux_client(self, value: str) -> None:
        self.settings.linux_client = value

    @property
    def rosemary_app_path(self) -> str:
        return self.settings.rosemary_app_path

    @rosemary_app_path.setter
    def rosemary_app_path(self, value: str) -> None:
        self.settings.rosemary_app_path = value

    @property
    def rosemary_binary_path(self) -> str:
        return self.settings.rosemary_binary_path

    @rosemary_binary_path.setter
    def rosemary_binary_path(self, value: str) -> None:
        self.settings.rosemary_binary_path = value

    @property
    def rosemary_prefix_path(self) -> str:
        return self.settings.rosemary_prefix_path

    @rosemary_prefix_path.setter
    def rosemary_prefix_path(self, value: str) -> None:
        self.settings.rosemary_prefix_path = value

    @property
    def macos_auth_source(self) -> str:
        return self.settings.macos_auth_source

    @macos_auth_source.setter
    def macos_auth_source(self, value: str) -> None:
        self.settings.macos_auth_source = one_of(value, MACOS_AUTH_SOURCES)

    #
    # FastFlags
    #

    @property
    def custom_fflags_enabled(self) -> bool:
        return self.settings.custom_fflags_enabled

    @custom_fflags_enabled.setter
    def custom_fflags_enabled(self, value: bool) -> None:
        self.settings.custom_fflags_enabled = value

    @property
    def custom_fflags(self) -> dict[str, str]:
        return dict(self.settings.custom_fflags)

    @custom_fflags.setter
    def custom_fflags(self, value: object) -> None:
        self.settings.custom_fflags = fflags.custom_fflags(value)

    @property
    def custom_fflag_disabled(self) -> list[str]:
        return list(self.settings.custom_fflag_disabled)

    @custom_fflag_disabled.setter
    def custom_fflag_disabled(self, value: object) -> None:
        self.settings.custom_fflag_disabled = fflags.flag_names(value)

    @property
    def custom_fflag_folders(self) -> dict[str, list[str]]:
        return dict(self.settings.custom_fflag_folders)

    @custom_fflag_folders.setter
    def custom_fflag_folders(self, value: object) -> None:
        self.settings.custom_fflag_folders = fflags.fflag_folders(value)

    @property
    def custom_fflag_disabled_folders(self) -> list[str]:
        return list(self.settings.custom_fflag_disabled_folders)

    @custom_fflag_disabled_folders.setter
    def custom_fflag_disabled_folders(self, value: object) -> None:
        self.settings.custom_fflag_disabled_folders = fflags.flag_names(value)

    @property
    def custom_fflag_keybinds(self) -> dict[str, fflags.Binding]:
        return dict(self.settings.custom_fflag_keybinds)

    @custom_fflag_keybinds.setter
    def custom_fflag_keybinds(self, value: object) -> None:
        self.settings.custom_fflag_keybinds = fflags.keybinds(value)

    @property
    def custom_fflag_folder_keybinds(self) -> dict[str, fflags.Binding]:
        return dict(self.settings.custom_fflag_folder_keybinds)

    @custom_fflag_folder_keybinds.setter
    def custom_fflag_folder_keybinds(self, value: object) -> None:
        self.settings.custom_fflag_folder_keybinds = fflags.keybinds(value)

    @property
    def custom_fflag_actions(self) -> dict[str, JsonObject]:
        return dict(self.settings.custom_fflag_actions)

    @custom_fflag_actions.setter
    def custom_fflag_actions(self, value: object) -> None:
        self.settings.custom_fflag_actions = fflags.fflag_actions(value)

    #
    # Dashboard
    #

    @property
    def close_scraped_games_on_open(self) -> bool:
        return self.settings.close_scraped_games_on_open

    @close_scraped_games_on_open.setter
    def close_scraped_games_on_open(self, value: bool) -> None:
        self.settings.close_scraped_games_on_open = value

    @property
    def close_scraped_games_menu_on_open(self) -> bool:
        return self.settings.close_scraped_games_menu_on_open

    @close_scraped_games_menu_on_open.setter
    def close_scraped_games_menu_on_open(self, value: bool) -> None:
        self.settings.close_scraped_games_menu_on_open = value

    @property
    def close_viewer_on_replace(self) -> bool:
        return self.settings.close_viewer_on_replace

    @close_viewer_on_replace.setter
    def close_viewer_on_replace(self, value: bool) -> None:
        self.settings.close_viewer_on_replace = value

    @property
    def show_replacer_notifications(self) -> bool:
        return self.settings.show_replacer_notifications

    @show_replacer_notifications.setter
    def show_replacer_notifications(self, value: bool) -> None:
        self.settings.show_replacer_notifications = value

    @property
    def show_names(self) -> bool:
        return self.settings.show_names

    @show_names.setter
    def show_names(self, value: bool) -> None:
        self.settings.show_names = value

    @property
    def show_creator_id(self) -> bool:
        return self.settings.show_creator_id

    @show_creator_id.setter
    def show_creator_id(self, value: bool) -> None:
        self.settings.show_creator_id = value

    @property
    def export_naming(self) -> list[str]:
        return list(self.settings.export_naming)

    @export_naming.setter
    def export_naming(self, value: Iterable[str]) -> None:
        self.settings.export_naming = list(value)

    @property
    def scraper_blacklist(self) -> list[str]:
        return list(self.settings.scraper_blacklist)

    @scraper_blacklist.setter
    def scraper_blacklist(self, value: Iterable[str]) -> None:
        self.settings.scraper_blacklist = list(value)

    @property
    def subplace_blacklist(self) -> list[str]:
        return list(self.settings.subplace_blacklist)

    @subplace_blacklist.setter
    def subplace_blacklist(self, value: Iterable[str]) -> None:
        self.settings.subplace_blacklist = list(value)

    @property
    def subplace_blacklist_mode(self) -> str:
        return self.settings.subplace_blacklist_mode

    @subplace_blacklist_mode.setter
    def subplace_blacklist_mode(self, value: str) -> None:
        self.settings.subplace_blacklist_mode = one_of(value, ('block', 'stall'))

    @property
    def profile_picture_entries(self) -> list[JsonObject]:
        return [entry.model_dump() for entry in self.settings.profile_picture_entries]

    @profile_picture_entries.setter
    def profile_picture_entries(self, value: Iterable[Mapping[str, object]]) -> None:
        self.settings.profile_picture_entries = [
            ProfilePicture.model_validate(dict(row)) for row in value
        ]

    @property
    def username_spoofer(self) -> JsonObject:
        return self.settings.username_spoofer.model_dump()

    @username_spoofer.setter
    def username_spoofer(self, value: Mapping[str, object]) -> None:
        self.settings.username_spoofer = SpooferChoices.model_validate(dict(value))

    #
    # Layout
    #

    @property
    def window_geometry(self) -> str:
        return self.layout.window_geometry

    @window_geometry.setter
    def window_geometry(self, value: str) -> None:
        self.layout.window_geometry = value

    @property
    def scraper_search_columns(self) -> list[str]:
        return list(self.layout.scraper_search_columns)

    @scraper_search_columns.setter
    def scraper_search_columns(self, value: Iterable[str]) -> None:
        self.layout.scraper_search_columns = list(value)

    @property
    def scraper_column_visibility(self) -> dict[str, bool]:
        return dict(self.layout.scraper_column_visibility)

    @scraper_column_visibility.setter
    def scraper_column_visibility(self, value: Mapping[str, bool]) -> None:
        self.layout.scraper_column_visibility = dict(value)

    @property
    def fflag_browser_source(self) -> str:
        return self.layout.fflag_browser_source

    @fflag_browser_source.setter
    def fflag_browser_source(self, value: str) -> None:
        self.layout.fflag_browser_source = one_of(value, ('public', 'client'))

    #
    # App state
    #

    @property
    def first_time_setup_complete(self) -> bool:
        return self.state.first_time_setup_complete

    @first_time_setup_complete.setter
    def first_time_setup_complete(self, value: bool) -> None:
        self.state.first_time_setup_complete = value

    @property
    def env_proxy_migration_v1_complete(self) -> bool:
        return self.state.env_proxy_migration_v1_complete

    @env_proxy_migration_v1_complete.setter
    def env_proxy_migration_v1_complete(self, value: bool) -> None:
        self.state.env_proxy_migration_v1_complete = value

    @property
    def read_only_lock_migration_v1_complete(self) -> bool:
        return self.state.read_only_lock_migration_v1_complete

    @read_only_lock_migration_v1_complete.setter
    def read_only_lock_migration_v1_complete(self, value: bool) -> None:
        self.state.read_only_lock_migration_v1_complete = value

    @property
    def custom_fflags_warning_accepted(self) -> bool:
        return self.state.custom_fflags_warning_accepted

    @custom_fflags_warning_accepted.setter
    def custom_fflags_warning_accepted(self, value: bool) -> None:
        self.state.custom_fflags_warning_accepted = value

    @property
    def linux_fflag_keybind_setup_prompted(self) -> bool:
        return self.state.linux_fflag_keybind_setup_prompted

    @linux_fflag_keybind_setup_prompted.setter
    def linux_fflag_keybind_setup_prompted(self, value: bool) -> None:
        self.state.linux_fflag_keybind_setup_prompted = value

    @property
    def macos_rosemary_notice_shown(self) -> bool:
        return self.state.macos_rosemary_notice_shown

    @macos_rosemary_notice_shown.setter
    def macos_rosemary_notice_shown(self, value: bool) -> None:
        self.state.macos_rosemary_notice_shown = value

    @property
    def time_wasted_seconds(self) -> int:
        return self.state.time_wasted_seconds

    @time_wasted_seconds.setter
    def time_wasted_seconds(self, value: int) -> None:
        self.state.time_wasted_seconds = value

    #
    # Upstream proxies, grouped into one record each in the model
    #

    @property
    def upstream_http_connect_host(self) -> str:
        return self.settings.http_connect.host

    @upstream_http_connect_host.setter
    def upstream_http_connect_host(self, value: str) -> None:
        self.settings.http_connect = replaced(self.settings.http_connect, host=value)

    @property
    def upstream_http_connect_port(self) -> int:
        return self.settings.http_connect.port

    @upstream_http_connect_port.setter
    def upstream_http_connect_port(self, value: int) -> None:
        self.settings.http_connect = replaced(self.settings.http_connect, port=value)

    @property
    def upstream_http_connect_username(self) -> str:
        return self.settings.http_connect.username

    @upstream_http_connect_username.setter
    def upstream_http_connect_username(self, value: str) -> None:
        self.settings.http_connect = replaced(self.settings.http_connect, username=value)

    @property
    def upstream_http_connect_password(self) -> str:
        return self.settings.http_connect.password

    @upstream_http_connect_password.setter
    def upstream_http_connect_password(self, value: str) -> None:
        self.settings.http_connect = replaced(self.settings.http_connect, password=value)

    @property
    def upstream_socks5_host(self) -> str:
        return self.settings.socks5.host

    @upstream_socks5_host.setter
    def upstream_socks5_host(self, value: str) -> None:
        self.settings.socks5 = replaced(self.settings.socks5, host=value)

    @property
    def upstream_socks5_port(self) -> int:
        return self.settings.socks5.port

    @upstream_socks5_port.setter
    def upstream_socks5_port(self, value: int) -> None:
        self.settings.socks5 = replaced(self.settings.socks5, port=value)

    @property
    def upstream_socks5_username(self) -> str:
        return self.settings.socks5.username

    @upstream_socks5_username.setter
    def upstream_socks5_username(self, value: str) -> None:
        self.settings.socks5 = replaced(self.settings.socks5, username=value)

    @property
    def upstream_socks5_password(self) -> str:
        return self.settings.socks5.password

    @upstream_socks5_password.setter
    def upstream_socks5_password(self, value: str) -> None:
        self.settings.socks5 = replaced(self.settings.socks5, password=value)

    #
    # Settings with platform rules
    #

    @property
    def proxy_features_enabled(self) -> bool:
        """The user's proxy preference; always off on macOS builds without Rosemary."""
        if sys.platform == 'darwin' and not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            return False
        return self.settings.proxy_features_enabled

    @proxy_features_enabled.setter
    def proxy_features_enabled(self, value: bool) -> None:
        available = sys.platform != 'darwin' or macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
        self.settings.proxy_features_enabled = value and available

    @property
    def macos_rosemary_enabled(self) -> bool:
        """Whether the user opted into Fleasion-managed Rosemary on macOS."""
        return macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE and self.settings.macos_rosemary_enabled

    @macos_rosemary_enabled.setter
    def macos_rosemary_enabled(self, value: bool) -> None:
        self.settings.macos_rosemary_enabled = (
            value and macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
        )

    @property
    def custom_accent_color(self) -> str:
        """The ``#rrggbb`` color behind the custom accent."""
        return self.settings.custom_accent_color

    @custom_accent_color.setter
    def custom_accent_color(self, value: str) -> None:
        # Anything but a color leaves the saved one alone
        if (resolved := accent_name(value)).startswith('#'):
            self.settings.custom_accent_color = resolved

    #
    # Column widths
    #

    def column_widths(self, table: ColumnTable) -> dict[str, int]:
        """Saved widths of a table's columns, by column key."""
        match table:
            case 'replacer':
                return dict(self.layout.replacer_column_widths)
            case 'scraper':
                return dict(self.layout.scraper_column_widths)
            case 'proxy_traffic':
                return dict(self.layout.proxy_traffic_column_widths)
            case 'auto_replace_rules':
                return dict(self.layout.auto_replace_rules_column_widths)

    def set_column_widths(self, table: ColumnTable, widths: Mapping[str, int]) -> None:
        match table:
            case 'replacer':
                self.layout.replacer_column_widths = dict(widths)
            case 'scraper':
                self.layout.scraper_column_widths = dict(widths)
            case 'proxy_traffic':
                self.layout.proxy_traffic_column_widths = dict(widths)
            case 'auto_replace_rules':
                self.layout.auto_replace_rules_column_widths = dict(widths)

    #
    # Export naming
    #

    def is_export_naming_enabled(self, option: str) -> bool:
        return option in self.settings.export_naming

    def toggle_export_naming(self, option: str) -> bool:
        """Toggle an export naming option and return its new state."""
        options = self.settings.export_naming
        enabled = option not in options
        self.settings.export_naming = (
            [*options, option] if enabled else [o for o in options if o != option]
        )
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
        return [name for name in self.settings.enabled_configs if name in names]

    @enabled_configs.setter
    def enabled_configs(self, value: Iterable[str]) -> None:
        self._profiles.invalidate_replacements()
        self.settings.enabled_configs = list(value)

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
        stored = self.settings.last_config
        return stored if stored in names else next(iter(names), DEFAULT_CONFIG)

    @last_config.setter
    def last_config(self, value: str) -> None:
        self.settings.last_config = value
        self.reconcile_configs()

    def reconcile_configs(self) -> bool:
        """Drop enabled and last configs whose files are gone; return whether anything changed."""
        self._profiles.ensure_default()
        names = self.config_names
        changed = False

        enabled = self.settings.enabled_configs
        if (kept := [name for name in enabled if name in names]) != enabled:
            self.settings.enabled_configs = kept
            changed = True

        if self.settings.last_config not in names:
            self.settings.last_config = next(iter(names), DEFAULT_CONFIG)
            changed = True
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
        self.settings.enabled_configs = [
            new_name if name == old_name else name for name in self.settings.enabled_configs
        ]
        if self.settings.last_config == old_name:
            self.settings.last_config = new_name
        self._profiles.invalidate_replacements()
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
