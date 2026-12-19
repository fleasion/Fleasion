"""Real settings objects for tests, kept in a throwaway folder."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, cast

from fleasion.config.app_config import AppConfig
from fleasion.config.migrations import SETTINGS_VERSION, VERSION_KEY
from fleasion.config.profiles import ConfigProfiles
from fleasion.config.settings_file import SettingsFile

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonObject


def config_with(**values: object) -> AppConfig:
    """An ``AppConfig`` loaded from ``values``, as if this build had saved them.

    Keys are spelled as on disk, so flat ``upstream_*`` keys fill the upstream
    proxy records. The settings file and configs folder live in a fresh
    temporary folder.
    """
    folder = Path(tempfile.mkdtemp(prefix='fleasion-test-config-'))
    # Saved by this build, so no migration rewrites them
    stored = {VERSION_KEY: SETTINGS_VERSION, **values}
    file = SettingsFile(folder / 'settings.json', cast('JsonObject', stored))
    profiles = ConfigProfiles(folder / 'configs', file.settings)
    return AppConfig(file.settings, file.layout, file.state, profiles, file)
