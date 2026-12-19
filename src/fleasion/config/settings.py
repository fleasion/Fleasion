"""Typed settings: what each one holds, its default and how it's validated.

The models do no file access. ``SettingsFile`` loads them and saves their
changes. On disk the keys stay flat, so older builds can read the file; the
models only group them in code.

Every field falls back to its default on its own when the stored value is
invalid, so one damaged entry never resets the rest of the file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Final, Literal

from psygnal import EventedModel
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    OnErrorOmit,
    SerializerFunctionWrapHandler,
    StrictInt,
    StringConstraints,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_core import PydanticUseDefault

from fleasion.appearance import (
    DEFAULT_ACCENT,
    DEFAULT_COLOR_MODE,
    AppearanceStyle,
    ColorMode,
    accent_name,
    appearance_style as _appearance_style,
    color_mode as _color_mode,
)
from fleasion.utils.formats.json_types import JsonObject, as_object_dict
from fleasion.utils.linux.client_keys import LinuxClientKey
lazy from fleasion.localization import normalize_language
lazy from fleasion.utils.linux import client_registry as linux_clients

from . import fflags
from .types import ProxyMode, UpstreamMode

if TYPE_CHECKING:
    from collections.abc import Collection


#
# Value types
#


def _between(low: int, high: int | None = None) -> AfterValidator:
    """Clamp a number into a range instead of rejecting it."""

    def clamp(value: int) -> int:
        value = max(low, value)
        return value if high is None else min(high, value)

    return AfterValidator(clamp)


Percent = Annotated[int, _between(0, 100)]
"""A whole percentage, clamped to 0–100."""

Port = Annotated[int, _between(0, 65535)]
"""A TCP port, where 0 means unset."""

Count = Annotated[int, _between(0)]
"""A whole number from zero up."""

Host = Annotated[str, StringConstraints(strip_whitespace=True)]
"""A host name without surrounding whitespace."""

Names = list[OnErrorOmit[str]]
"""Strings, skipping anything that isn't one."""

Widths = dict[str, OnErrorOmit[Annotated[StrictInt, Field(gt=0)]]]
"""Positive column widths by column key, skipping anything that isn't one."""


def _language(value: object) -> str:
    return normalize_language(value if isinstance(value, str) else 'en')


def _linux_client(value: object) -> str:
    """``auto`` or a key from the live Linux client registry."""
    key = value.casefold() if isinstance(value, str) else 'auto'
    try:
        supported: Collection[str] = linux_clients.LINUX_CLIENTS_BY_KEY
    except ImportError, AttributeError:
        # Isolated config loading still works without the platform modules;
        # Sober is the compatibility implementation
        supported = {LinuxClientKey.SOBER}
    return key if key == 'auto' or key in supported else 'auto'


def _custom_accent(value: object) -> str:
    if not (resolved := accent_name(value)).startswith('#'):
        msg = 'A custom accent must be a #rrggbb color'
        raise ValueError(msg)
    return resolved


MACOS_AUTH_SOURCES: Final = (
    '',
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
"""Where macOS sign-in can come from; empty picks automatically."""

type MacOSAuthSource = Literal[
    '', 'manual', 'Chrome', 'Safari', 'Firefox', 'Brave', 'Edge', 'Chromium', 'Opera', 'Vivaldi'
]


def one_of[Choice: str](value: str, choices: tuple[Choice, ...]) -> Choice:
    """``value`` if it's one of ``choices``, otherwise the first choice."""
    return next((choice for choice in choices if choice == value), choices[0])


def replaced[R: BaseModel](record: R, **changes: object) -> R:
    """A validated copy of a frozen record with some values changed."""
    return type(record).model_validate({**record.model_dump(), **changes})


def _lowercase(value: object) -> object:
    """Enum values are stored lowercase; accept older capitalized ones."""
    return value.lower() if isinstance(value, str) else value


#
# Shared behaviour
#


def _default_on_error(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
    """A bad value resets only its own field, never the whole model."""
    try:
        return handler(value)
    except ValidationError:
        raise PydanticUseDefault from None


class Record(BaseModel):
    """A small group of values that's always replaced as a whole."""

    model_config = ConfigDict(frozen=True)

    @field_validator('*', mode='wrap')
    @classmethod
    def _fall_back(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        return _default_on_error(value, handler)


class Section(EventedModel):
    """Values the app changes one at a time and subscribes to by field."""

    model_config = ConfigDict(validate_assignment=True)

    @field_validator('*', mode='wrap')
    @classmethod
    def _fall_back(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        return _default_on_error(value, handler)


#
# Records
#


class UpstreamProxy(Record):
    """An upstream proxy's address and sign-in."""

    host: Host = ''
    port: Port = 0
    username: str = ''
    password: str = Field(default='', repr=False)


class SpooferChoices(Record):
    """What the username spoofer shows, and whether to keep it between runs."""

    save_settings: bool = False
    others_name: str = ''
    others_apply_ingame: bool = False
    others_verified: bool = False
    self_name: str = ''
    self_apply_ingame: bool = False
    self_verified: bool = False
    self_game_creator: bool = False


class ProfilePicture(Record):
    """One Profile Picture replacement."""

    model_config = ConfigDict(str_strip_whitespace=True)

    enabled: bool = True
    target: str = ''
    image_url: str = ''


_UPSTREAM_GROUPS: Final = {'http_connect': 'upstream_http_connect_', 'socks5': 'upstream_socks5_'}
"""Upstream proxy records, by field, and the prefix of their flat keys on disk."""


#
# Preferences
#


class Settings(Section):
    """The user's preferences."""

    # Appearance
    appearance_style: Annotated[AppearanceStyle, BeforeValidator(_appearance_style)] = 'Glass'
    color_mode: Annotated[ColorMode, BeforeValidator(_color_mode)] = DEFAULT_COLOR_MODE
    accent_color: Annotated[str, BeforeValidator(accent_name)] = DEFAULT_ACCENT
    custom_accent_color: Annotated[str, BeforeValidator(_custom_accent)] = '#a17dff'
    language: Annotated[str, BeforeValidator(_language)] = 'en'
    always_on_top: bool = False

    # Previews
    audio_volume: Percent = 70
    obj_show_grid: bool = True
    obj_show_wireframe: bool = False

    # Startup and exit
    open_dashboard_on_launch: bool = True
    run_on_boot: bool = True
    desktop_integration: bool = True
    close_to_tray: bool = True
    auto_delete_cache_on_exit: bool = True
    clear_cache_on_launch: bool = True
    close_env_proxy_roblox_on_exit: bool = True
    multi_instance_launching: bool = False

    # Proxy
    proxy_features_enabled: bool = True
    proxy_mode: Annotated[ProxyMode, BeforeValidator(_lowercase)] = ProxyMode.ENV
    upstream_transport_mode: Annotated[UpstreamMode, BeforeValidator(_lowercase)] = (
        UpstreamMode.AUTO
    )
    wire_preserving_passthrough: bool = False
    http_connect: UpstreamProxy = UpstreamProxy()
    socks5: UpstreamProxy = UpstreamProxy()
    vpn_compat_max_assetdelivery_connections: Annotated[int, _between(1, 128)] = 16
    vpn_compat_max_cdn_connections: Annotated[int, _between(1, 256)] = 32
    proxy_traffic_preserve: bool = False
    auto_replace_rules: list[OnErrorOmit[dict[str, str | bool]]] = []

    # Roblox files
    strip_textures: bool = False
    lock_roblox_files_read_only: bool = False
    skip_non_player_anim_replace: bool = False

    # Linux and macOS clients
    linux_client: Annotated[str, BeforeValidator(_linux_client)] = 'auto'
    rosemary_app_path: str = ''
    rosemary_binary_path: str = ''
    rosemary_prefix_path: str = ''
    macos_auth_source: MacOSAuthSource = ''
    # Left out of the file until it's turned on, so dormant builds add no key
    macos_rosemary_enabled: bool = Field(default=False, exclude_if=lambda enabled: not enabled)

    # FastFlags
    custom_fflags_enabled: bool = False
    custom_fflags: Annotated[dict[str, str], BeforeValidator(fflags.custom_fflags)] = {}
    custom_fflag_disabled: Annotated[list[str], BeforeValidator(fflags.flag_names)] = []
    custom_fflag_folders: Annotated[
        dict[str, list[str]], BeforeValidator(fflags.fflag_folders)
    ] = {}
    custom_fflag_disabled_folders: Annotated[list[str], BeforeValidator(fflags.flag_names)] = []
    custom_fflag_keybinds: Annotated[
        dict[str, fflags.Binding], BeforeValidator(fflags.keybinds)
    ] = {}
    custom_fflag_folder_keybinds: Annotated[
        dict[str, fflags.Binding], BeforeValidator(fflags.keybinds)
    ] = {}
    custom_fflag_actions: Annotated[
        dict[str, JsonObject], BeforeValidator(fflags.fflag_actions)
    ] = {}

    # Dashboard
    close_scraped_games_on_open: bool = True
    close_scraped_games_menu_on_open: bool = True
    close_viewer_on_replace: bool = True
    show_replacer_notifications: bool = True
    show_names: bool = True
    show_creator_id: bool = False
    export_naming: Names = ['name', 'id']
    scraper_blacklist: Names = []
    subplace_blacklist: Names = []
    subplace_blacklist_mode: Literal['block', 'stall'] = 'block'
    profile_picture_entries: list[OnErrorOmit[ProfilePicture]] = []
    username_spoofer: SpooferChoices = SpooferChoices()

    # Configs
    enabled_configs: Names = []
    last_config: str = 'Default'

    @model_validator(mode='before')
    @classmethod
    def _gather_upstream_proxies(cls, data: Any) -> Any:
        """Group the flat ``upstream_*`` keys on disk into their records."""
        if (stored := as_object_dict(data)) is None:
            return data
        gathered = dict(stored)
        for field, prefix in _UPSTREAM_GROUPS.items():
            if field not in gathered:
                gathered[field] = {
                    name: gathered.pop(prefix + name)
                    for name in UpstreamProxy.model_fields
                    if prefix + name in gathered
                }
        return gathered

    @model_serializer(mode='wrap')
    def _spread_upstream_proxies(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Store the upstream proxy records as the flat keys older builds read."""
        data: dict[str, Any] = handler(self)
        for field, prefix in _UPSTREAM_GROUPS.items():
            for name, value in data.pop(field, {}).items():
                data[prefix + name] = value
        return data


#
# Layout and app state
#


class Layout(Section):
    """How windows and tables were last arranged."""

    window_geometry: str = ''
    replacer_column_widths: Widths = {}
    scraper_column_widths: Widths = {}
    proxy_traffic_column_widths: Widths = {}
    auto_replace_rules_column_widths: Widths = {}
    scraper_column_visibility: dict[str, OnErrorOmit[bool]] = {
        'hash_name': True,
        'creator': False,
        'asset_id': True,
        'type': True,
        'size': True,
        'cached_at': True,
        'url': False,
    }
    scraper_search_columns: Names = []
    fflag_browser_source: Literal['public', 'client'] = 'public'


class AppState(Section):
    """What Fleasion has already done or shown on this machine."""

    first_time_setup_complete: bool = False
    env_proxy_migration_v1_complete: bool = False
    read_only_lock_migration_v1_complete: bool = False
    custom_fflags_warning_accepted: bool = False
    linux_fflag_keybind_setup_prompted: bool = False
    # Left out of the file until it's shown, so dormant builds add no key
    macos_rosemary_notice_shown: bool = Field(default=False, exclude_if=lambda shown: not shown)
    time_wasted_seconds: Count = 0


SECTIONS: Final = (Settings, Layout, AppState)
"""Every section stored in the settings file."""


def stored_keys() -> frozenset[str]:
    """Every key the sections read from the file, as it's spelled on disk."""
    keys = {name for section in SECTIONS for name in section.model_fields}
    for field, prefix in _UPSTREAM_GROUPS.items():
        keys.discard(field)
        keys.update(prefix + name for name in UpstreamProxy.model_fields)
    return frozenset(keys)
