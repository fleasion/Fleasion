"""Roblox process, cache and launch helpers for the current operating system.

Each platform package has a ``desktop`` backend with the same functions. This
module re-exports the active one so callers need not branch on the platform.
"""

from __future__ import annotations

import sys
from typing import Any

if sys.platform == 'win32':
    from .windows import desktop as _backend
    from .windows.desktop import (
        delete_cache,
        get_roblox_player_exe_path,
        get_roblox_process_identity,
        get_roblox_studio_exe_path,
        is_roblox_running,
        is_studio_running,
        launch_as_standard_user,
        open_folder,
        show_message_box,
        terminate_roblox,
        wait_for_roblox_exit,
        wait_for_roblox_window,
    )
elif sys.platform == 'darwin':
    from .macos import desktop as _backend
    from .macos.desktop import (
        delete_cache,
        get_roblox_player_exe_path,
        get_roblox_process_identity,
        get_roblox_studio_exe_path,
        is_roblox_running,
        is_studio_running,
        launch_as_standard_user,
        open_folder,
        show_message_box,
        terminate_roblox,
        wait_for_roblox_exit,
        wait_for_roblox_window,
    )
elif sys.platform.startswith('linux'):
    from .linux import desktop as _backend
    from .linux.desktop import (
        delete_cache,
        get_roblox_player_exe_path,
        get_roblox_process_identity,
        get_roblox_studio_exe_path,
        is_roblox_running,
        is_studio_running,
        launch_as_standard_user,
        open_folder,
        show_message_box,
        terminate_roblox,
        wait_for_roblox_exit,
        wait_for_roblox_window,
    )
else:
    msg = 'Fleasion supports Windows, macOS, and Linux only.'
    raise RuntimeError(msg)


__all__ = [
    'delete_cache',
    'get_roblox_player_exe_path',
    'get_roblox_process_identity',
    'get_roblox_studio_exe_path',
    'is_roblox_running',
    'is_studio_running',
    'launch_as_standard_user',
    'open_folder',
    'show_message_box',
    'terminate_roblox',
    'wait_for_roblox_exit',
    'wait_for_roblox_window',
]


def __getattr__(name: str) -> Any:
    """Forward less-common compatibility attributes to the active platform backend."""
    return getattr(_backend, name)
