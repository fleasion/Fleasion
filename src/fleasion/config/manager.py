"""Application settings, and the replacement configs they enable.

``ConfigManager`` is being retired. Its settings now live in the
``Settings``, ``Layout`` and ``AppState`` models that ``SettingsFile`` loads
and saves, and its properties pass straight through to them until each
caller takes the models directly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.utils.formats.json_types import as_json_object
from fleasion.utils.paths import CONFIG_FILE, CONFIGS_FOLDER

from . import fflags
from .gating import proxy_supported
from .json_files import inspect_config_file
from .profiles import DEFAULT_CONFIG, ConfigProfiles, is_valid_config_name, write_legacy_configs
from .settings import ColumnTable, ProfilePicture, SpooferChoices, replaced
from .settings_file import SettingsFile, read_settings

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path

    from psygnal import SignalInstance

    from fleasion.utils.formats.json_types import JsonObject

    from .json_files import ConfigFileInspection
    from .replacements import FilteredReplacements
    from .types import FileSignature, ReplacementMaps, ReplacementRules, ReplacementsSignature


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
        # Very old builds kept the configs inside the settings file
        stored = read_settings(CONFIG_FILE)
        if 'configs' in stored:
            write_legacy_configs(CONFIGS_FOLDER, as_json_object(stored['configs']) or {})
            stored = _legacy_settings(stored)

        self.file = SettingsFile(CONFIG_FILE, stored)
        self.settings = self.file.settings
        self.layout = self.file.layout
        self.state = self.file.state

        # Bind the folder now: deferred Qt callbacks must not follow module
        # globals that another test or application changes later
        self.profiles = ConfigProfiles(CONFIGS_FOLDER, self.settings)

        # Builds without Rosemary load the proxy, which is on by default, and an
        # earlier Rosemary opt-in as off. Write that now, so a later build doesn't
        # quietly turn either back on
        if not proxy_supported() and (
            stored.get('proxy_features_enabled', True) is True
            or stored.get('macos_rosemary_enabled') is True
        ):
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

    #
    # Startup and exit
    #

    #
    # Proxy
    #

    @property
    def auto_replace_rules(self) -> list[dict[str, str | bool]]:
        return [dict(rule) for rule in self.settings.auto_replace_rules]

    @auto_replace_rules.setter
    def auto_replace_rules(self, value: Iterable[dict[str, str | bool]]) -> None:
        self.settings.auto_replace_rules = list(value)

    #
    # Roblox files
    #

    #
    # Linux and macOS clients
    #

    #
    # FastFlags
    #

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
        return {folder: list(names) for folder, names in self.settings.custom_fflag_folders.items()}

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

    #
    # App state
    #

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

    #
    # Column widths
    #

    def column_widths(self, table: ColumnTable) -> dict[str, int]:
        return dict(self.layout.column_widths(table))

    def set_column_widths(self, table: ColumnTable, widths: Mapping[str, int]) -> None:
        self.layout.set_column_widths(table, widths)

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
        return self.profiles.folder

    @property
    def config_names(self) -> list[str]:
        return self.profiles.names()

    @staticmethod
    def is_valid_config_name(name: str) -> bool:
        """Whether ``name`` is safe to use as a Windows file name."""
        return is_valid_config_name(name)

    @property
    def enabled_configs(self) -> list[str]:
        return self.profiles.enabled

    @enabled_configs.setter
    def enabled_configs(self, value: Iterable[str]) -> None:
        self.profiles.enabled = value

    def is_config_enabled(self, name: str) -> bool:
        return self.profiles.is_enabled(name)

    def set_config_enabled(self, name: str, enabled: bool) -> None:
        self.profiles.set_enabled(name, enabled)

    def toggle_config_enabled(self, name: str) -> bool:
        return self.profiles.toggle_enabled(name)

    @property
    def last_config(self) -> str:
        return self.profiles.shown

    @last_config.setter
    def last_config(self, value: str) -> None:
        self.profiles.show(value)

    def reconcile_configs(self) -> bool:
        return self.profiles.reconcile()

    def refresh_config_names(self) -> None:
        """Pick up configs added or removed outside Fleasion."""
        self.profiles.reconcile()

    def create_config(self, name: str) -> bool:
        return self.profiles.create(name)

    def duplicate_config(self, name: str, new_name: str) -> bool:
        return self.profiles.duplicate(name, new_name)

    def delete_config(self, name: str) -> bool:
        return self.profiles.delete(name)

    def rename_config(self, old_name: str, new_name: str) -> bool:
        return self.profiles.rename(old_name, new_name)

    def inspect_config_file(self, path: Path) -> ConfigFileInspection:
        """Inspect an external file without changing it or requiring a .json suffix."""
        return inspect_config_file(path)

    def import_config_file(self, path: Path) -> Path:
        return self.profiles.import_file(path)

    #
    # Rules and replacements
    #

    def get_replacement_rules(self, config_name: str) -> ReplacementRules:
        return self.profiles.rules(config_name)

    def set_replacement_rules(self, config_name: str, rules: ReplacementRules) -> None:
        self.profiles.set_rules(config_name, rules)

    @property
    def replacement_rules(self) -> ReplacementRules:
        """Rules of the config the dashboard shows."""
        return self.profiles.rules(self.profiles.shown)

    @replacement_rules.setter
    def replacement_rules(self, value: ReplacementRules) -> None:
        self.profiles.set_rules(self.profiles.shown, value)

    def iter_enabled_rules(self) -> Iterator[tuple[str, int, JsonObject]]:
        return self.profiles.iter_enabled_rules()

    def enabled_configs_signature(self) -> ReplacementsSignature:
        return self.profiles.enabled_signature()

    @property
    def replacements_generation(self) -> int:
        return self.profiles.generation

    def invalidate_replacements_cache(self) -> None:
        self.profiles.invalidate_replacements()

    def get_all_replacements(self) -> ReplacementMaps:
        maps, _filtered = self.profiles.compiled(tuple(self.profiles.enabled))
        return maps

    def get_filtered_replacements(self) -> FilteredReplacements:
        _maps, filtered = self.profiles.compiled(tuple(self.profiles.enabled))
        return filtered

    def resolve_local_path(self, value: str | Path) -> Path:
        return self.profiles.resolve_local_path(value)

    def portable_local_path(self, path: str | Path) -> str:
        return self.profiles.portable_local_path(path)
