"""Everything Fleasion keeps between runs, loaded once at startup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Self

from fleasion.utils.formats.json_types import as_json_object
from fleasion.utils.paths import CONFIG_FILE, CONFIGS_FOLDER

from .migrations import VERSION_KEY
from .profiles import DEFAULT_CONFIG, ConfigProfiles
from .settings import Settings
from .settings_file import SettingsFile

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.utils.formats.json_types import JsonObject

    from .settings import AppState, Layout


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

    @classmethod
    def load(cls, settings_path: Path | None = None, configs_folder: Path | None = None) -> Self:
        """Load the settings file and configs folder, by default from the user's config folder.

        Raises
        ------
        SettingsLoadError
            If the settings file exists but can't be read as settings.
        """
        settings_path = CONFIG_FILE if settings_path is None else settings_path
        configs_folder = CONFIGS_FOLDER if configs_folder is None else configs_folder

        stored = cls._recover_legacy_configs(SettingsFile.read(settings_path), configs_folder)
        file = SettingsFile(settings_path, stored)
        profiles = ConfigProfiles(configs_folder, file.settings)

        # Builds without Rosemary load the proxy, which is on by default, and an
        # earlier Rosemary opt-in as off. Write that now, so a later build doesn't
        # quietly turn either back on
        if not Settings.proxy_supported() and (
            stored.get('proxy_features_enabled', True) is True
            or stored.get('macos_rosemary_enabled') is True
        ):
            file.flush()

        return cls(file.settings, file.layout, file.state, profiles, file)

    @staticmethod
    def _recover_legacy_configs(stored: JsonObject, configs_folder: Path) -> JsonObject:
        """Write out configs very old builds kept inside the settings file.

        Those builds didn't version their settings. Any config that can't be
        written yet is kept under its own key, for each later launch to try again.
        """
        pending = as_json_object(stored.pop(UNWRITTEN_CONFIGS_KEY, None)) or {}
        if 'configs' in stored and VERSION_KEY not in stored:
            pending = {**(as_json_object(stored['configs']) or {}), **pending}
            stored = {
                'strip_textures': stored.get('strip_textures', False),
                'last_config': stored.get('active_config', DEFAULT_CONFIG),
            }
        if pending and (unwritten := ConfigProfiles.write_legacy(configs_folder, pending)):
            stored[UNWRITTEN_CONFIGS_KEY] = unwritten
        return stored
