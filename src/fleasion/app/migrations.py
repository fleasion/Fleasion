"""Ordered one-time upgrades of what older Fleasion builds left on this machine.

Settings have their own, in :mod:`fleasion.config.migrations`. Those only edit
the loaded settings, and also run when a helper just reads them, so anything
that touches the disk or the system belongs here instead.

Append new migrations to the end of ``MIGRATIONS``, named ``_v<n>_<what>``
after their position; never reorder or remove one, since the saved state
counts how many have run. New installs run them all, so each must do nothing
when it finds nothing to upgrade. One that raises ``OSError`` holds up those
after it until it succeeds, so it should only do so when trying again can help.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from fleasion.utils.logging import log_buffer
lazy from fleasion.app.moved_folders import move_old_folders

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.config.settings import AppState

type Migration = Callable[[], None]


#
# Migrations
#


def _v1_move_folders_into_the_settings_folder() -> None:
    """Move the scraper cache, exports and converted meshes to where they are kept now."""
    move_old_folders()


MIGRATIONS: Final[tuple[Migration, ...]] = (_v1_move_folders_into_the_settings_folder,)
"""Every migration in order."""


#
# Running
#


def run_migrations(state: AppState) -> None:
    """Run the migrations this machine hasn't had yet, before anything uses what they change.

    Stops at the first that fails, to resume there on the next launch.
    """
    done = state.migrations_run
    for number, migration in enumerate(MIGRATIONS[done:], start=done + 1):
        try:
            migration()
        except OSError as exc:
            log_buffer.log('Startup', f'Migration {number} failed, retrying next launch: {exc}')
            return
        state.migrations_run = number
