"""Types shared by hotkey widgets and platform controllers."""

from __future__ import annotations

lazy from fleasion.gui.linux_hotkeys import LinuxCustomFFlagHotkeyController, LinuxHotkeyService
lazy from fleasion.gui.windows_hotkeys import (
    WindowsCustomFFlagHotkeyController,
    WindowsHotkeyService,
)

type HotkeyService = WindowsHotkeyService | LinuxHotkeyService
type CustomFFlagHotkeyController = (
    WindowsCustomFFlagHotkeyController | LinuxCustomFFlagHotkeyController
)
