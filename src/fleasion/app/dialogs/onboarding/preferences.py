"""Startup integrations and, on Linux, the preferred Roblox client."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, override

from PySide6.QtWidgets import QCheckBox, QComboBox, QVBoxLayout

from fleasion.localization import tr
lazy from fleasion.utils.linux import desktop as platform_linux

from .page import CONTROL_HEIGHT, SetupPage, card, paragraph

if TYPE_CHECKING:
    from fleasion.config.app_config import AppConfig

AUTO_CLIENT: Final = 'auto'
"""Client key that lets Fleasion pick whichever installed client is running."""


@dataclass(frozen=True, slots=True)
class StartupOptions:
    run_on_boot: bool
    desktop_integration: bool


class PreferencesPage(SetupPage):
    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._saved_client = config.settings.linux_client
        self._clients_loaded = False

        # Startup integrations
        self.boot = QCheckBox()
        self.boot.setChecked(config.settings.run_on_boot)
        self.shortcut = QCheckBox()
        self.shortcut.setChecked(config.settings.desktop_integration)

        options = QVBoxLayout()
        for option in (self.boot, self.shortcut):
            option.setMinimumHeight(CONTROL_HEIGHT)
            options.addWidget(option)
        self.body.addWidget(card(options))

        # Platform note, which labels the Linux client picker for screen readers
        self.note = paragraph()
        self.client = QComboBox()
        self.client.setMinimumHeight(CONTROL_HEIGHT)
        self.note.setBuddy(self.client)
        self.body.addWidget(self.note)
        self.body.addWidget(self.client)

    def options(self) -> StartupOptions:
        return StartupOptions(
            run_on_boot=self.boot.isChecked(),
            desktop_integration=self.shortcut.isChecked(),
        )

    def linux_client(self) -> str | None:
        """The chosen client key, or None when no client was offered."""
        key = self.client.currentData()
        return None if key is None else str(key)

    def _load_clients(self) -> None:
        # Flatpak discovery can run external commands, so wait until this page is shown
        if self._clients_loaded:
            return
        self._clients_loaded = True

        installed = platform_linux.linux_client_installations()
        if not installed:
            return
        self.client.addItem('', AUTO_CLIENT)
        for item in installed:
            self.client.addItem(item.display_name, str(item.key))
        self.client.setCurrentIndex(max(0, self.client.findData(self._saved_client)))

    @override
    def translate(self) -> None:
        self.set_heading(tr('onboarding.preferences.title'), tr('onboarding.preferences.hint'))
        self.boot.setText(tr('onboarding.preferences.boot'))
        self.shortcut.setText(tr('onboarding.preferences.shortcut'))

        if sys.platform.startswith('linux'):
            self._load_clients()
            self._translate_clients()
        elif sys.platform == 'win32':
            self.note.setText(tr('app.startup_integration.windows_note').strip())

        self.note.setVisible(bool(self.note.text()))
        self.client.setVisible(self.client.count() > 0)

    def _translate_clients(self) -> None:
        if not self.client.count():
            self.note.setText(tr('settings.linux_client.not_found'))
            return
        self.note.setText(tr('settings.linux_client.first_launch'))
        self.client.setItemText(self.client.findData(AUTO_CLIENT), tr('ui.gui.settings_tab.auto'))
