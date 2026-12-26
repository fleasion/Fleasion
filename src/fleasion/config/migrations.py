"""Ordered upgrades for settings files written by older Fleasion builds.

Every migration edits the settings loaded from disk in place, before defaults
fill the gaps, so it sees exactly what the older build saved. A file at
version ``n`` has run the first ``n`` migrations and still needs the rest.
Files from before versioning have no version and run them all.

Append new migrations to the end of ``MIGRATIONS``, named ``_v<n>_<what>``
after the version they upgrade to; never reorder or remove one, since a
file's version is a position in that tuple.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from fleasion.appearance import DEFAULT_ACCENT, DEFAULT_COLOR_MODE, accent_name, color_mode
from fleasion.utils import log_buffer

from .values import int_value

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.utils.formats.json_types import JsonObject

type Migration = Callable[[JsonObject], None]

VERSION_KEY: Final = 'settings_version'
"""Settings key recording how many migrations a file has run."""


#
# Migrations
#


def _v1_enable_the_active_config(settings: JsonObject) -> None:
    """Turn the single active config into the first entry of the enabled list."""
    if 'active_config' not in settings or 'enabled_configs' in settings:
        return
    active = settings.pop('active_config')
    settings['enabled_configs'] = [active]
    settings['last_config'] = active


def _v2_split_the_combined_theme(settings: JsonObject) -> None:
    """Split the old combined theme into a style, a color mode and an accent."""
    settings.pop('glass_backdrop', None)
    settings.pop('glass_opacity', None)

    # Choices made after the split win over the old combined theme
    legacy = settings.pop('theme', 'System')
    glass = legacy == 'Glass'
    settings.setdefault('appearance_style', 'Glass' if glass else 'Fusion')
    settings.setdefault('color_mode', 'Dark' if glass else color_mode(legacy))
    settings.setdefault('accent_color', accent_name(settings.pop('glass_accent', 'Ice')))


def _v3_rerun_onboarding(settings: JsonObject) -> None:
    """Walk existing users through the new setup dialog once."""
    settings['first_time_setup_complete'] = False


def _v4_drop_runtime_and_retired_keys(settings: JsonObject) -> None:
    """Drop debug flags that older builds saved by mistake, and retired settings."""
    for key in ('_runtime_proxy_debug', '_runtime_proxy_debug_mode', 'auto_convert_anim_rig'):
        settings.pop(key, None)


def _v5_switch_to_the_default_look(settings: JsonObject) -> None:
    """Reset everyone's style, theme and accent to the defaults once, whatever they used."""
    settings['appearance_style'] = 'Glass'
    settings['color_mode'] = DEFAULT_COLOR_MODE
    settings['accent_color'] = DEFAULT_ACCENT


MIGRATIONS: Final[tuple[Migration, ...]] = (
    _v1_enable_the_active_config,
    _v2_split_the_combined_theme,
    _v3_rerun_onboarding,
    _v4_drop_runtime_and_retired_keys,
    _v5_switch_to_the_default_look,
)
"""Every migration in order; ``MIGRATIONS[n]`` upgrades a file from version ``n``."""

SETTINGS_VERSION: Final = len(MIGRATIONS)
"""Version of settings written by this build."""


#
# Running
#


def migrate(settings: JsonObject) -> bool:
    """Run the migrations ``settings`` hasn't had yet and stamp the new version.

    A file from a newer build is left untouched, version included, so going
    back to an older build never runs a migration twice.

    Returns
    -------
    bool
        Whether any migration ran, meaning the upgraded settings should be saved.
    """
    version = max(0, int_value(settings.get(VERSION_KEY)))
    if version >= SETTINGS_VERSION:
        return False

    for migration in MIGRATIONS[version:]:
        migration(settings)
    settings[VERSION_KEY] = SETTINGS_VERSION

    log_buffer.log('Settings', f'Upgraded settings from version {version} to {SETTINGS_VERSION}')
    return True
