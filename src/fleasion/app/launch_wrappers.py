"""Keeping Fleasion's launch wrapper in Quadra and Nutmeg in step with the setting."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.utils import log_buffer
from fleasion.utils.linux import desktop as platform_linux
from fleasion.utils.linux.clients import launch_wrapper

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.config.settings import Settings
    from fleasion.utils.linux.client_keys import LinuxClientKey


class LaunchWrapperUpdates:
    """Adds or removes the wrapper, once a launcher that would undo it is closed."""

    def __init__(self, settings: Settings, ask_to_reopen: Callable[[str], None]) -> None:
        self._settings = settings
        self._ask_to_reopen = ask_to_reopen
        self._asked: set[LinuxClientKey] = set()

        if not settings.launch_wrapper:
            # Turned off while a launcher was open, and Fleasion closed first
            launch_wrapper.pending.update(launch_wrapper.WRAPPED_LAUNCHERS)

    def apply(self) -> None:
        """Change the launchers that are waiting for it and aren't open."""
        if not launch_wrapper.pending:
            return
        for installation in platform_linux.wrapped_launcher_installations():
            key = installation.key
            if key not in launch_wrapper.pending:
                continue

            name = installation.display_name
            if launch_wrapper.is_launcher_open(key):
                if self._settings.launch_wrapper and key not in self._asked:
                    self._asked.add(key)
                    log_buffer.log('Launcher', f'Waiting for {name} to close')
                    self._ask_to_reopen(name)
                continue

            launch_wrapper.pending.discard(key)
            path = platform_linux.launcher_settings_path(installation)
            if not self._settings.launch_wrapper:
                launch_wrapper.uninstall(key, path)
            elif not launch_wrapper.is_installed(key, path) and launch_wrapper.install(key, path):
                log_buffer.log('Launcher', f'Added the launch wrapper to {name}')
