"""Everything Fleasion keeps between runs, loaded once at startup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from fleasion.utils.formats.json_types import as_json_object
from fleasion.utils.paths import CONFIG_FILE, CONFIGS_FOLDER

from .gating import proxy_supported
from .migrations import VERSION_KEY
from .profiles import DEFAULT_CONFIG, ConfigProfiles, write_legacy_configs
from .settings_file import SettingsFile, read_settings

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.utils.formats.json_types import JsonObject

    from .settings import AppState, Layout, Settings


UNWRITTEN_CONFIGS_KEY: Final = 'unwritten_legacy_configs'
"""Where configs from a very old settings file wait until they can be written out."""


@dataclass(frozen=True, slots=True)
class AppConfig:
    """The settings sections, the replacement configs and the file that saves them.

    Code that needs one part takes that part; only the app's top-level
    windows and services take the whole.

    Attributes
    ----------
    settings : Settings
        The user's preferences.
    layout : Layout
        How windows and tables were last arranged.
    state : AppState
        What Fleasion has already done or shown on this machine.
    profiles : ConfigProfiles
        The replacement configs, and which are enabled and shown.
    file : SettingsFile
        Saves the three sections shortly after they change.
    """

    settings: Settings
    layout: Layout
    state: AppState
    profiles: ConfigProfiles
    file: SettingsFile


def load_app_config(
    settings_path: Path | None = None, configs_folder: Path | None = None
) -> AppConfig:
    """Load the settings file and configs folder, by default from the user's config folder.

    Raises
    ------
    SettingsLoadError
        If the settings file exists but can't be read as settings.
    """
    settings_path = CONFIG_FILE if settings_path is None else settings_path
    configs_folder = CONFIGS_FOLDER if configs_folder is None else configs_folder

    # Very old builds, which didn't version their settings, kept the configs
    # inside the settings file. Any that can't be written out yet are kept
    # under their own key, for each later launch to try again
    stored = read_settings(settings_path)
    pending = as_json_object(stored.pop(UNWRITTEN_CONFIGS_KEY, None)) or {}
    if 'configs' in stored and VERSION_KEY not in stored:
        pending = {**(as_json_object(stored['configs']) or {}), **pending}
        stored = _legacy_settings(stored)
    if pending and (unwritten := write_legacy_configs(configs_folder, pending)):
        stored[UNWRITTEN_CONFIGS_KEY] = unwritten

    file = SettingsFile(settings_path, stored)
    profiles = ConfigProfiles(configs_folder, file.settings)

    # Builds without Rosemary load the proxy, which is on by default, and an
    # earlier Rosemary opt-in as off. Write that now, so a later build doesn't
    # quietly turn either back on
    if not proxy_supported() and (
        stored.get('proxy_features_enabled', True) is True
        or stored.get('macos_rosemary_enabled') is True
    ):
        file.flush()

    return AppConfig(file.settings, file.layout, file.state, profiles, file)


def reset_settings(path: Path) -> None:
    """Replace the settings file with defaults, only after the user chose to."""
    SettingsFile(path, stored={}).flush()


def _legacy_settings(stored: JsonObject) -> JsonObject:
    """The settings very old builds kept beside their configs in one file."""
    return {
        'strip_textures': stored.get('strip_textures', False),
        'last_config': stored.get('active_config', DEFAULT_CONFIG),
    }
