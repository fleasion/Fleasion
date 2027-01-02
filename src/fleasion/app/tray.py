"""System tray implementation."""

from __future__ import annotations

import ctypes
import os
import sys
from functools import partial
from typing import TYPE_CHECKING, Literal, cast, override
lazy from pathlib import Path

lazy from fleasion.gui import linux_hotkeys, windows_hotkeys
lazy from fleasion.utils.integration import autostart, shortcuts as desktop_integration
lazy from fleasion.utils.macos import desktop as platform_macos, proxy_helper as macos_proxy_helper
lazy from fleasion.utils.windows.toast import show_toast

if sys.platform == 'win32':
    import winreg

from PySide6.QtCore import QRect, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QIcon,
    QPalette,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from fleasion.app.compatibility import RestartHandoffUncertain
from fleasion.app.dialogs.startup import show_run_on_boot_failure
from fleasion.app.elevation import (
    is_admin as _app_is_admin,
    relaunch_as_admin as _relaunch_as_admin,
)
from fleasion.app.linux_client_mismatch import LinuxClientMismatchWatcher
from fleasion.app.restart import restart_fleasion_normally
from fleasion.appearance import ACCENT_KEYS, COLOR_MODES, STYLES
from fleasion.config.types import ProxyMode
from fleasion.gui import (
    AboutWindow,
    DashboardWindow,
    DeleteCacheWindow,
    LogsWindow,
    ThemeManager,
)
from fleasion.gui.appearance_controls import choice_label, swatch_icon
from fleasion.gui.bindings import bind_check, bind_member
from fleasion.gui.subplace_joiner_tab import SubplaceJoinerTab
from fleasion.localization import tr
from fleasion.metadata import APP_METADATA
from fleasion.utils import (
    CONFIG_DIR,
    LOGS_DIR,
    get_icon_path,
    is_roblox_running,
    log_buffer,
    open_folder,
    run_in_thread,
    time_tracker,
)
from fleasion.utils.linux.client_registry import LINUX_CLIENTS_BY_KEY
from fleasion.utils.playtime import PLAYTIME

if TYPE_CHECKING:
    from fleasion.app.macos_menu_bridge import MacOSMenuBridge
    from fleasion.app.roblox_monitor import RobloxExitMonitor
    from fleasion.config.app_config import AppConfig
    from fleasion.gui.hotkeys.types import CustomFFlagHotkeyController
    from fleasion.modifications.manager import ModificationManager
    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.master import ProxyMaster
    from fleasion.proxy.runtime.env_lifecycle import EnvProxyLifecycleController


def _register_notification_app_id(app_id: str, icon_path: Path | None) -> bool:
    if sys.platform != 'win32':
        return False

    key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf'SOFTWARE\Classes\AppUserModelId\{app_id}')
    winreg.SetValueEx(key, 'DisplayName', 0, winreg.REG_EXPAND_SZ, APP_METADATA.name)
    winreg.SetValueEx(key, 'IconBackgroundColor', 0, winreg.REG_SZ, '00000000')
    if icon_path is not None:
        winreg.SetValueEx(key, 'IconUri', 0, winreg.REG_SZ, str(icon_path))
    winreg.SetValueEx(key, 'ShowInSettings', 0, winreg.REG_DWORD, 1)
    try:
        key.Close()
    except OSError:
        log_buffer.log('Tray', 'Failed to close notification registry key')
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(  # pyright: ignore[reportAttributeAccessIssue]
        app_id
    )
    return True


APP_KOFI = 'ko-fi.com/fleasion'
_NOTIFICATION_APP_ID = f'{APP_METADATA.name}.Notifications'


def _is_xfce_desktop() -> bool:
    """Return whether the current desktop environment is XFCE."""
    desktop_values = (
        os.environ.get('XDG_CURRENT_DESKTOP', ''),
        os.environ.get('XDG_SESSION_DESKTOP', ''),
        os.environ.get('DESKTOP_SESSION', ''),
    )
    return any('xfce' in value.casefold() for value in desktop_values)


class _XfceTrayNotification(QWidget):
    """A readable tray notification for XFCE's inconsistent native palette."""

    closed = Signal(object)

    def __init__(self, title: str, message: str, icon: QIcon, dark: bool, timeout: int) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # A translucent top-level surface can lose its stylesheet background under XFCE/X11.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setObjectName('FleasionXfceTrayNotification')
        self.setWindowTitle(title)
        self.setWindowIcon(icon)

        if dark:
            background = '#2b2b2b'
            foreground = '#f4f4f4'
            secondary = '#d8d8d8'
            border = '#626262'
        else:
            background = '#fffdf2'
            foreground = '#202020'
            secondary = '#353535'
            border = '#b7b7b7'

        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(background))
        palette.setColor(QPalette.ColorRole.WindowText, QColor(foreground))
        self.setPalette(palette)
        self.setAutoFillBackground(True)

        self.setStyleSheet(
            f"""
            QWidget#FleasionXfceTrayNotification {{
                background-color: {background};
                color: {foreground};
                border: 1px solid {border};
                border-radius: 8px;
            }}
            QLabel#FleasionXfceTrayNotificationTitle {{
                color: {foreground};
                background: transparent;
                border: none;
                font-weight: 700;
            }}
            QLabel#FleasionXfceTrayNotificationMessage {{
                color: {secondary};
                background: transparent;
                border: none;
            }}
            QPushButton#FleasionXfceTrayNotificationClose {{
                color: {secondary};
                background: transparent;
                border: none;
                font-size: 16px;
                padding: 0;
            }}
            QPushButton#FleasionXfceTrayNotificationClose:hover {{
                color: {foreground};
                background: {border};
                border-radius: 4px;
            }}
            """
        )

        icon_label = QLabel()
        icon_label.setFixedSize(32, 32)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if not icon.isNull():
            icon_label.setPixmap(icon.pixmap(32, 32))

        title_label = QLabel(title)
        title_label.setObjectName('FleasionXfceTrayNotificationTitle')

        message_label = QLabel(message)
        message_label.setObjectName('FleasionXfceTrayNotificationMessage')
        message_label.setWordWrap(True)
        message_label.setMinimumWidth(320)
        message_label.setMaximumWidth(420)

        close_button = QPushButton(tr('ui.tray.text'))
        close_button.setObjectName('FleasionXfceTrayNotificationClose')
        close_button.setFixedSize(24, 24)
        close_button.setToolTip(tr('ui.tray.close_notification'))
        close_button.clicked.connect(self.close)

        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(3)
        text_layout.addWidget(title_label)
        text_layout.addWidget(message_label)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 10)
        layout.setSpacing(8)
        layout.addWidget(icon_label)
        layout.addLayout(text_layout, 1)
        layout.addWidget(close_button, 0, Qt.AlignmentFlag.AlignTop)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)
        self._timer.start(timeout)

    def show_near_tray(self, tray_geometry: QRect) -> None:
        """Show the notification beside the tray icon without taking focus."""
        self.adjustSize()
        screen = None
        if not tray_geometry.isNull():
            screen = QApplication.screenAt(tray_geometry.center())
        if screen is None:
            screen = QApplication.primaryScreen()

        if screen is not None:  # pyright: ignore[reportUnnecessaryComparison]
            available = screen.availableGeometry()
            width = self.width()
            height = self.height()
            if tray_geometry.isNull():
                x = available.right() - width - 12
                y = available.bottom() - height - 12
            else:
                x = tray_geometry.center().x() - width // 2
                x = max(available.left() + 8, min(x, available.right() - width - 8))
                if tray_geometry.center().y() >= available.center().y():
                    y = max(available.top() + 8, tray_geometry.top() - height - 8)
                else:
                    y = min(available.bottom() - height - 8, tray_geometry.bottom() + 8)
            self.move(x, y)

        self.show()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        self.closed.emit(self)
        super().closeEvent(event)


def _is_admin() -> bool:
    if sys.platform == 'darwin' or sys.platform.startswith('linux'):
        return hasattr(os, 'geteuid') and os.geteuid() == 0
    try:
        return bool(
            ctypes.windll.shell32.IsUserAnAdmin()  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownArgumentType]
        )
    except AttributeError, OSError:
        return False


class SystemTray:
    """System tray icon with menu."""

    def __init__(
        self,
        app: QApplication,
        app_config: AppConfig,
        proxy_master: ProxyMaster,
        mod_manager: ModificationManager | None = None,
        roblox_monitor: RobloxExitMonitor | None = None,
    ) -> None:
        self.app = app
        self.app_config = app_config
        self.proxy_master = proxy_master
        self.mod_manager = mod_manager
        self.roblox_monitor = roblox_monitor
        proxy_master.joined_games.save = SubplaceJoinerTab.save_recent_place_id
        proxy_master.joined_games.track = PLAYTIME.start
        self._playtime_timer = QTimer()
        self._playtime_timer.timeout.connect(lambda: PLAYTIME.tick(running=is_roblox_running()))
        self._playtime_timer.start(5_000)

        self.custom_fflag_hotkeys: CustomFFlagHotkeyController | None = None
        hotkey_controller: CustomFFlagHotkeyController | None = None
        if sys.platform == 'win32':
            hotkey_controller = windows_hotkeys.WindowsCustomFFlagHotkeyController(
                app_config.settings, proxy_master, app
            )
        elif sys.platform.startswith('linux'):
            hotkey_controller = linux_hotkeys.LinuxCustomFFlagHotkeyController(
                app_config.settings, proxy_master, app
            )

        self.custom_fflag_hotkeys = hotkey_controller
        if hotkey_controller is not None:
            hotkey_controller.sync()

        # Keep references to open windows to prevent garbage collection
        self.open_windows: list[QWidget] = []
        self.dashboard_window: DashboardWindow | None = None
        self._exiting = False
        self._dashboard_close_notice_shown = False
        self._notification_app_id: str | None = None
        self._xfce_notification: _XfceTrayNotification | None = None
        self._tray_cleaned_up = False
        self._macos_menu_bridge: MacOSMenuBridge | None = None
        self._linux_client_mismatch_watcher: LinuxClientMismatchWatcher | None = None
        self._linux_client_mismatch_dialog: QMessageBox | None = None

        # Create tray icon
        self.tray = QSystemTrayIcon()
        self._set_icon()
        self._update_tooltip()

        # Create menu
        self.menu = QMenu()
        self._create_menu()
        self.menu.aboutToShow.connect(self._ensure_exit_action_enabled)
        if sys.platform != 'darwin':
            self.tray.setContextMenu(self.menu)

        ThemeManager.events().changed.connect(self._sync_appearance_actions)
        app_config.settings.follow(self.tray, 'always_on_top', slot=self._apply_always_on_top)

        # Connect tray activation signal
        self.tray.activated.connect(self._on_tray_activated)

        # macOS displays its menu in a separate accessory-only process.
        if sys.platform != 'darwin':
            self.tray.show()
        if sys.platform == 'darwin':
            log_buffer.log('Tray', 'macOS status item is owned by the accessory menu agent')
        elif not QSystemTrayIcon.isSystemTrayAvailable():
            log_buffer.log('Tray', 'No system tray/menu-bar host is available')
        elif not self.tray.isVisible():
            log_buffer.log('Tray', 'System tray/menu-bar icon did not become visible')
        else:
            log_buffer.log(
                'Tray',
                'System tray/menu-bar host is available and icon visibility was requested',
            )

        if sys.platform.startswith('linux'):
            watcher = LinuxClientMismatchWatcher(app_config, proxy_master, self.tray)
            watcher.mismatch_detected.connect(self._show_linux_client_mismatch)
            self._linux_client_mismatch_watcher = watcher

    def _set_icon(self) -> None:
        """Set the tray icon."""
        if icon_path := get_icon_path():
            self.tray.setIcon(QIcon(str(icon_path)))
        else:
            # Use a default icon if none is available
            self.tray.setIcon(
                self.app.style().standardIcon(self.app.style().StandardPixmap.SP_ComputerIcon)
            )

    def _update_tooltip(self) -> None:
        """Update the tooltip text based on proxy status."""
        status = (
            tr('tray.status.running') if self.proxy_master.is_running else tr('tray.status.stopped')
        )
        self.tray.setToolTip(tr('ui.tray.value_value', value0=APP_METADATA.name, value1=status))

    def _create_menu(self) -> None:
        """Create the tray menu."""
        # Title (disabled)
        title_action = QAction(
            tr('ui.tray.value_v_value', value0=APP_METADATA.name, value1=APP_METADATA.version),
            self.menu,
        )
        title_action.setEnabled(False)
        self.menu.addAction(title_action)

        self.menu.addSeparator()

        # Main action - Dashboard
        self.dashboard_action = QAction(tr('ui.tray.dashboard'), self.menu)
        self.dashboard_action.triggered.connect(self._toggle_dashboard)
        self.menu.addAction(self.dashboard_action)

        # Configs submenu
        self.configs_menu = QMenu(tr('ui.tray.configs'), self.menu)
        self.configs_menu.aboutToShow.connect(self._populate_configs_menu)
        self.menu.addMenu(self.configs_menu)

        self.menu.addSeparator()

        # Windows
        cache_action = QAction(tr('ui.tray.clear_cache'), self.menu)
        cache_action.triggered.connect(self._show_delete_cache)
        self.menu.addAction(cache_action)

        logs_action = QAction(tr('ui.tray.logs'), self.menu)
        logs_action.triggered.connect(self.show_logs)
        self.menu.addAction(logs_action)

        open_logs_action = QAction(tr('ui.tray.open_log_folder'), self.menu)
        open_logs_action.triggered.connect(lambda: open_folder(LOGS_DIR))
        self.menu.addAction(open_logs_action)

        about_action = QAction(tr('ui.tray.about'), self.menu)
        about_action.triggered.connect(self.show_about)
        self.menu.addAction(about_action)

        self.menu.addSeparator()

        # Discord copy
        discord_action = QAction(tr('ui.tray.discord'), self.menu)
        discord_action.triggered.connect(self.copy_discord)
        self.menu.addAction(discord_action)

        # Donate
        donate_action = QAction(tr('ui.tray.donate'), self.menu)
        donate_action.triggered.connect(self.open_kofi)
        self.menu.addAction(donate_action)

        self.menu.addSeparator()

        # Settings submenu
        self._create_settings_menu()

        self.menu.addSeparator()

        # Exit
        self.exit_action = QAction(tr('ui.tray.exit'), self.menu)
        self.exit_action.setEnabled(True)
        self.exit_action.triggered.connect(self.exit_app)
        self.menu.addAction(self.exit_action)

    def _ensure_exit_action_enabled(self) -> None:
        """Keep quit available even when other tray actions are temporarily disabled."""
        exit_action = getattr(self, 'exit_action', None)
        if exit_action is not None:
            exit_action.setEnabled(True)

    def _populate_configs_menu(self) -> None:
        """Populate the Configs submenu with current configs."""
        self.configs_menu.clear()
        for name in self.app_config.profiles.names():
            action = QAction(name, self.configs_menu)
            action.setCheckable(True)
            action.setChecked(self.app_config.profiles.is_enabled(name))

            def toggle_config(_checked: bool = False, config_name: str = name) -> None:
                self._toggle_config(config_name)

            action.triggered.connect(toggle_config)
            self.configs_menu.addAction(action)

    def _toggle_config(self, name: str) -> None:
        """Toggle a config's enabled state."""
        self.app_config.profiles.toggle_enabled(name)

    def _create_settings_menu(self) -> None:
        """Create the Settings submenu."""
        settings_menu = QMenu(tr('ui.tray.settings'), self.menu)

        self.cache_scraper_action = QAction(tr('ui.tray.enable_cache_scraper'), settings_menu)
        self.cache_scraper_action.setCheckable(True)
        self.cache_scraper_action.setChecked(self._is_cache_scraper_enabled())
        self.cache_scraper_action.triggered.connect(self._toggle_cache_scraper)
        settings_menu.addAction(self.cache_scraper_action)
        settings_menu.addSeparator()

        appearance_menu = QMenu(tr('settings.appearance.section'), settings_menu)
        self.style_actions: dict[str, QAction] = {}
        self.color_mode_actions: dict[str, QAction] = {}
        self.accent_actions: dict[str, QAction] = {}
        self._accent_menu: QMenu | None = None
        for key, label, choices, actions in (
            ('style', tr('settings.appearance.style'), STYLES, self.style_actions),
            (
                'color_mode',
                tr('settings.appearance.color_mode'),
                COLOR_MODES,
                self.color_mode_actions,
            ),
            ('accent', tr('settings.appearance.accent'), ACCENT_KEYS, self.accent_actions),
        ):
            submenu = QMenu(label, appearance_menu)
            if key == 'accent':
                self._accent_menu = submenu
            group = QActionGroup(submenu)
            group.setExclusive(True)
            for name in choices:
                text = name if name == 'Fusion' else choice_label(name)
                action = QAction(text, submenu)
                if key == 'accent':
                    action.setIcon(
                        swatch_icon(name, custom_color=self.app_config.settings.custom_accent_color)
                    )
                action.setCheckable(True)
                group.addAction(action)
                action.triggered.connect(partial(self._set_appearance, key, name))
                submenu.addAction(action)
                actions[name] = action
            appearance_menu.addMenu(submenu)
        self._sync_appearance_actions()
        settings_menu.addMenu(appearance_menu)

        # Export naming submenu
        export_menu = QMenu(tr('ui.tray.export_naming'), settings_menu)

        # Export naming actions (checkboxes)
        self.export_naming_actions: dict[str, QAction] = {}
        for option, label in [
            ('name', tr('tray.export_naming.name')),
            ('id', tr('tray.export_naming.id')),
            ('hash', tr('tray.export_naming.hash')),
        ]:
            action = QAction(label, export_menu)
            action.setCheckable(True)
            bind_member(action, self.app_config.settings, 'export_naming', option)
            export_menu.addAction(action)
            self.export_naming_actions[option] = action

        settings_menu.addMenu(export_menu)

        # Convenience submenu
        convenience_menu = QMenu(tr('ui.tray.convenience'), settings_menu)

        # Always on Top toggle
        self.always_on_top_action = QAction(tr('ui.tray.always_on_top'), convenience_menu)
        self.always_on_top_action.setCheckable(True)
        bind_check(self.always_on_top_action, self.app_config.settings, 'always_on_top')
        convenience_menu.addAction(self.always_on_top_action)

        # Open dashboard on launch
        self.open_dashboard_action = QAction(
            tr('ui.tray.open_dashboard_on_start'), convenience_menu
        )
        self.open_dashboard_action.setCheckable(True)
        bind_check(self.open_dashboard_action, self.app_config.settings, 'open_dashboard_on_launch')
        convenience_menu.addAction(self.open_dashboard_action)

        # Auto delete cache on Roblox exit
        self.auto_delete_cache_action = QAction(
            tr('ui.tray.auto_clear_cache_on_exit'), convenience_menu
        )
        self.auto_delete_cache_action.setCheckable(True)
        bind_check(
            self.auto_delete_cache_action, self.app_config.settings, 'auto_delete_cache_on_exit'
        )
        convenience_menu.addAction(self.auto_delete_cache_action)

        # Clear cache on launch
        self.clear_cache_action = QAction(tr('ui.tray.clear_cache_on_launch'), convenience_menu)
        self.clear_cache_action.setCheckable(True)
        bind_check(self.clear_cache_action, self.app_config.settings, 'clear_cache_on_launch')
        convenience_menu.addAction(self.clear_cache_action)

        # Run on Boot
        self.run_on_boot_action = QAction(
            tr('ui.tray.run_on_boot'),
            convenience_menu,
        )
        self.run_on_boot_action.setCheckable(True)
        self._show_run_on_boot()
        self.app_config.settings.follow(
            self.run_on_boot_action, 'run_on_boot', slot=self._show_run_on_boot
        )
        self.run_on_boot_action.triggered.connect(self._toggle_run_on_boot)
        convenience_menu.addAction(self.run_on_boot_action)

        self.desktop_integration_action = QAction(
            tr('ui.tray.create_desktop_start_menu_integration_on_boot'), convenience_menu
        )
        self.desktop_integration_action.setCheckable(True)
        self._show_desktop_integration()
        self.app_config.settings.follow(
            self.desktop_integration_action,
            'desktop_integration',
            slot=self._show_desktop_integration,
        )
        self.desktop_integration_action.triggered.connect(self._toggle_desktop_integration)
        convenience_menu.addAction(self.desktop_integration_action)

        # Close Roblox on Open
        self.close_scraped_games_action = QAction(
            tr('ui.tray.close_roblox_on_open'), convenience_menu
        )
        self.close_scraped_games_action.setCheckable(True)
        bind_check(
            self.close_scraped_games_action,
            self.app_config.settings,
            'close_scraped_games_on_open',
        )
        convenience_menu.addAction(self.close_scraped_games_action)

        # Close to Tray
        self.close_to_tray_action = QAction(tr('ui.tray.close_to_tray'), convenience_menu)
        self.close_to_tray_action.setCheckable(True)
        bind_check(self.close_to_tray_action, self.app_config.settings, 'close_to_tray')
        convenience_menu.addAction(self.close_to_tray_action)

        settings_menu.addMenu(convenience_menu)

        # Scraper submenu
        scraper_menu = QMenu(tr('ui.tray.scraper'), settings_menu)

        # Show Names
        self.show_names_action = QAction(tr('ui.tray.show_names'), scraper_menu)
        self.show_names_action.setCheckable(True)
        bind_check(self.show_names_action, self.app_config.settings, 'show_names')
        scraper_menu.addAction(self.show_names_action)

        # Show User ID
        self.show_creator_id_action = QAction(tr('ui.tray.show_user_id'), scraper_menu)
        self.show_creator_id_action.setCheckable(True)
        bind_check(self.show_creator_id_action, self.app_config.settings, 'show_creator_id')
        scraper_menu.addAction(self.show_creator_id_action)

        settings_menu.addMenu(scraper_menu)

        scraped_games_menu = QMenu(tr('ui.tray.scraped_games'), settings_menu)
        self.show_replacer_notifications_action = QAction(
            tr('ui.tray.show_replacer_notifications'), scraped_games_menu
        )
        self.show_replacer_notifications_action.setCheckable(True)
        bind_check(
            self.show_replacer_notifications_action,
            self.app_config.settings,
            'show_replacer_notifications',
        )
        scraped_games_menu.addAction(self.show_replacer_notifications_action)
        self.close_viewer_on_replace_action = QAction(
            tr('ui.tray.close_viewer_on_replace'), scraped_games_menu
        )
        self.close_viewer_on_replace_action.setCheckable(True)
        bind_check(
            self.close_viewer_on_replace_action,
            self.app_config.settings,
            'close_viewer_on_replace',
        )
        scraped_games_menu.addAction(self.close_viewer_on_replace_action)
        self.close_scraped_games_menu_on_open_action = QAction(
            tr('ui.tray.close_scraped_games_menu_on_open'), scraped_games_menu
        )
        self.close_scraped_games_menu_on_open_action.setCheckable(True)
        bind_check(
            self.close_scraped_games_menu_on_open_action,
            self.app_config.settings,
            'close_scraped_games_menu_on_open',
        )
        scraped_games_menu.addAction(self.close_scraped_games_menu_on_open_action)
        settings_menu.addMenu(scraped_games_menu)

        self.menu.addMenu(settings_menu)

    def _cache_scraper(self) -> CacheScraper:
        return self.proxy_master.cache_scraper

    def _is_cache_scraper_enabled(self) -> bool:
        return self._cache_scraper().enabled

    def _set_cache_scraper_enabled(self, enabled: bool) -> None:
        self._cache_scraper().set_enabled(enabled)

        blocker = QSignalBlocker(self.cache_scraper_action)
        self.cache_scraper_action.setChecked(enabled)
        del blocker

        if self.dashboard_window:
            self.dashboard_window.set_cache_scraper_enabled(enabled=enabled)

    def _toggle_cache_scraper(self, checked: bool) -> None:
        self._set_cache_scraper_enabled(checked)

    def set_proxy_features_enabled(self, enabled: bool) -> None:
        """Persist and apply the top-level proxy feature toggle."""
        self.app_config.settings.proxy_features_enabled = enabled
        enabled = self.app_config.settings.proxy_features_enabled

        if enabled:
            if self.app_config.settings.proxy_mode is ProxyMode.ENV:
                # Env Proxy binds only a loopback high port. Any protected
                # macOS cacert.pem fallback is requested only if direct patching fails.
                self.proxy_master.start()
                if self.roblox_monitor is not None:
                    self.roblox_monitor.relaunch_running_players()
            elif sys.platform == 'darwin':
                if macos_proxy_helper.helper_is_ready():
                    self.proxy_master.start()
                else:
                    ok, detail = macos_proxy_helper.install_helper()
                    if ok:
                        self.proxy_master.start()
                    else:
                        self.app_config.settings.proxy_features_enabled = False
                        log_buffer.log(
                            'ProxyHelper',
                            f'macOS proxy helper installation failed: {detail}',
                        )
                        enabled = False
            elif sys.platform.startswith('linux') or _is_admin():
                self.proxy_master.start()
            else:
                log_buffer.log('Proxy', 'Proxy features enabled: requesting administrator relaunch')
                if self._save_for_relaunch() and _relaunch_as_admin():
                    self._exiting = True
                    self.app.quit()
                    return

                self.app_config.settings.proxy_features_enabled = False
                log_buffer.log(
                    'Proxy',
                    'Administrator relaunch did not happen; proxy features remain disabled',
                )
                enabled = False
        else:
            try:
                run_in_thread(self.proxy_master.stop)()
            except RuntimeError:
                self.proxy_master.stop()

        self.update_status()
        if self.dashboard_window:
            self.dashboard_window.set_proxy_features_enabled(enabled)

    def notify_proxy_mode_changed(self) -> None:
        """Let the dashboard's Proxy tab know hosts/env mode was switched in Settings."""
        if self.dashboard_window:
            self.dashboard_window.refresh_env_proxy_gate()

    def _sync_appearance_actions(self) -> None:
        for actions, current in (
            (self.style_actions, self.app_config.settings.appearance_style),
            (self.color_mode_actions, self.app_config.settings.color_mode),
            (self.accent_actions, self.app_config.settings.accent_color),
        ):
            for name, action in actions.items():
                action.setChecked(name == current or (name == 'Custom' and current.startswith('#')))
        # Theme and System swatches follow the active theme and desktop
        for name, action in self.accent_actions.items():
            action.setIcon(
                swatch_icon(name, custom_color=self.app_config.settings.custom_accent_color)
            )

    def _set_appearance(self, key: str, value: str, _checked: bool = False) -> None:
        if key in {'style', 'color_mode', 'accent'}:
            ThemeManager.set_preference(
                self.app_config.settings,
                cast("Literal['style', 'color_mode', 'accent']", key),
                value,
            )

    def _show_run_on_boot(self) -> None:
        with QSignalBlocker(self.run_on_boot_action):
            self.run_on_boot_action.setChecked(self.app_config.settings.run_on_boot)

    def _show_desktop_integration(self) -> None:
        with QSignalBlocker(self.desktop_integration_action):
            self.desktop_integration_action.setChecked(self.app_config.settings.desktop_integration)

    def _toggle_run_on_boot(self) -> None:
        """Toggle run-on-boot for the current platform."""
        checked = self.run_on_boot_action.isChecked()
        ok = autostart.sync_autostart(
            checked,
            CONFIG_DIR,
            proxy_mode=self.app_config.settings.proxy_mode,
        )
        if ok:
            self.app_config.settings.run_on_boot = checked
        else:
            if sys.platform == 'win32':
                if show_run_on_boot_failure(
                    None,
                    self.app_config.settings.proxy_mode,
                    enabled=checked,
                ):
                    self.app_config.settings.run_on_boot = checked
                    return
            # Revert UI state and show error dialog with detail
            self.run_on_boot_action.setChecked(not checked)

            top = QApplication.topLevelWidgets()
            parent = next((w for w in top if w.isVisible()), None)
            on_top = any(
                w.isVisible() and bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
                for w in top
            )
            warn = QMessageBox(parent)
            warn.setWindowTitle(tr('ui.tray.run_on_boot_failed'))
            warn.setIcon(QMessageBox.Icon.Warning)
            message = tr('tray.autostart.registration_failed')
            if sys.platform == 'win32':
                message += '\n\n' + autostart.windows_autostart_privilege_hint(
                    self.app_config.settings.proxy_mode
                )
            warn.setText(message)
            if on_top:
                warn.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            warn.exec()

    def _toggle_desktop_integration(self) -> None:
        """Toggle desktop/start-menu integration for the current platform."""
        checked = self.desktop_integration_action.isChecked()
        ok = desktop_integration.sync_desktop_integration(checked)
        if ok:
            self.app_config.settings.desktop_integration = checked
            if sys.platform.startswith('linux') and self.app_config.settings.run_on_boot:
                if not autostart.sync_autostart(
                    enabled=True,
                    config_dir=CONFIG_DIR,
                    proxy_mode=self.app_config.settings.proxy_mode,
                ):
                    top = QApplication.topLevelWidgets()
                    parent = next((w for w in top if w.isVisible()), None)
                    warn = QMessageBox(parent)
                    warn.setWindowTitle(tr('ui.tray.run_on_boot_failed'))
                    warn.setIcon(QMessageBox.Icon.Warning)
                    warn.setText(tr('ui.tray.failed_to_refresh_autostart_after_changing_desktop'))
                    warn.exec()
        else:
            self.desktop_integration_action.setChecked(not checked)

            top = QApplication.topLevelWidgets()
            parent = next((w for w in top if w.isVisible()), None)
            on_top = any(
                w.isVisible() and bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
                for w in top
            )
            warn = QMessageBox(parent)
            warn.setWindowTitle(tr('ui.tray.desktop_integration_failed'))
            warn.setIcon(QMessageBox.Icon.Warning)
            warn.setText(tr('ui.tray.failed_to_create_desktop_start_menu_integration'))
            if on_top:
                warn.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            warn.exec()

    def _apply_always_on_top(self) -> None:
        """Pin or unpin every visible window to match the setting."""
        enabled = self.app_config.settings.always_on_top
        for window in self.open_windows:
            if window.isVisible():
                window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
                window.show()

    def _apply_always_on_top_to_window(self, window: QWidget) -> None:
        """Apply always on top setting to a window."""
        if self.app_config.settings.always_on_top:
            flags = window.windowFlags()
            flags |= Qt.WindowType.WindowStaysOnTopHint
            window.setWindowFlags(flags)

    def _raise_open_window(self, kind: type[QWidget]) -> bool:
        """Bring back a window of this kind that is already open, if there is one."""
        for window in self.open_windows:
            if isinstance(window, kind):
                window.showNormal()
                window.show()
                window.raise_()
                window.activateWindow()
                return True
        return False

    def show_about(self) -> None:
        """Show About window — only one instance allowed."""
        if self._raise_open_window(AboutWindow):
            return
        window = AboutWindow()

        def remove_about(_obj: object | None = None) -> None:
            self._remove_window(window)

        window.destroyed.connect(remove_about)
        self.open_windows.append(window)
        self._apply_always_on_top_to_window(window)
        window.show()

    def show_logs(self) -> None:
        """Show Logs window — only one instance allowed."""
        if self._raise_open_window(LogsWindow):
            return
        window = LogsWindow()

        def remove_logs(_obj: object | None = None) -> None:
            self._remove_window(window)

        window.destroyed.connect(remove_logs)
        self.open_windows.append(window)
        self._apply_always_on_top_to_window(window)
        window.show()
        window.raise_()
        window.activateWindow()

    def show_replacer_config(self) -> None:
        """Show Replacer Config window (Dashboard)."""
        self._set_dashboard_foreground_mode(enabled=True)
        if self.dashboard_window:
            if self.dashboard_window.isMinimized():
                # Showing it alone leaves it in the taskbar, and showNormal()
                # would lose a maximised size
                state = self.dashboard_window.windowState()
                self.dashboard_window.setWindowState(state & ~Qt.WindowState.WindowMinimized)

            self.dashboard_window.show()
            self.dashboard_window.raise_()
            self.dashboard_window.activateWindow()
            return

        window = DashboardWindow(
            self.app_config,
            self.proxy_master,
            self.mod_manager,
            self.roblox_monitor,
            system_tray=self,
            hotkey_controller=self.custom_fflag_hotkeys,
        )
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        window.destroyed.connect(self._on_dashboard_destroyed)
        self.dashboard_window = window
        self.open_windows.append(window)
        # Note: DashboardWindow applies always_on_top in its __init__
        window.show()

    def _on_dashboard_destroyed(self) -> None:
        """Handle dashboard destruction."""
        self._set_dashboard_foreground_mode(enabled=False)
        if self.dashboard_window in self.open_windows:
            self.open_windows.remove(self.dashboard_window)
        self.dashboard_window = None
        if not self._exiting and not self.app_config.settings.close_to_tray:
            self.exit_app()

    def _open_linux_client_settings(self) -> None:
        """Open the Client selector without automatically changing any settings."""
        self.show_replacer_config()
        if self.dashboard_window is not None:
            self.dashboard_window.open_settings_tab()

    def _show_linux_client_mismatch(self, selected: str, running: str) -> None:
        if self._exiting or self._linux_client_mismatch_dialog is not None:
            return
        configured = LINUX_CLIENTS_BY_KEY.get(selected)
        detected = LINUX_CLIENTS_BY_KEY.get(running)
        if configured is None or detected is None:
            return
        log_buffer.log(
            'Launcher',
            f'Linux client mismatch: selected={selected}; running={running}; continuing proxy',
        )
        parent = (
            self.dashboard_window
            if self.dashboard_window is not None and self.dashboard_window.isVisible()
            else None
        )
        dialog = QMessageBox(parent)
        dialog.setWindowTitle(tr('app.linux_client.mismatch.title'))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText(
            tr(
                'app.linux_client.mismatch.message',
                selected=configured.display_name,
                running=detected.display_name,
            )
        )
        dialog.setInformativeText(
            tr('app.linux_client.mismatch.details', running=detected.display_name)
        )
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        open_settings = dialog.addButton(
            tr('app.linux_client.mismatch.open_settings'), QMessageBox.ButtonRole.ActionRole
        )
        dialog.addButton(tr('app.common.not_now'), QMessageBox.ButtonRole.RejectRole)

        def on_button_clicked(button: QAbstractButton) -> None:
            if button is open_settings:
                self._open_linux_client_settings()

        dialog.buttonClicked.connect(on_button_clicked)
        dialog.finished.connect(self._on_linux_client_mismatch_closed)
        self._linux_client_mismatch_dialog = dialog
        dialog.show()
        dialog.raise_()

    def _on_linux_client_mismatch_closed(self, _result: int) -> None:
        dialog = self._linux_client_mismatch_dialog
        self._linux_client_mismatch_dialog = None
        if dialog is not None:
            dialog.deleteLater()

    def _toggle_dashboard(self) -> None:
        """Toggle dashboard visibility."""
        window = self.dashboard_window
        if window and window.isVisible() and not window.isMinimized():
            window.hide()
            self._set_dashboard_foreground_mode(enabled=False)
        else:
            self.show_replacer_config()

    def _set_dashboard_foreground_mode(self, enabled: bool) -> None:
        """Keep the macOS dashboard visible when Fleasion loses focus."""
        if sys.platform != 'darwin':
            return
        if not platform_macos.set_application_foreground_mode(enabled):
            log_buffer.log('App', 'macOS dashboard activation-policy update was rejected')
        elif enabled and (icon_path := get_icon_path()):
            platform_macos.set_application_icon(icon_path)

    @property
    def exiting(self) -> bool:
        return self._exiting

    def set_macos_menu_bridge(self, bridge: MacOSMenuBridge) -> None:
        """Connect macOS notifications to the accessory-mode menu helper."""
        self._macos_menu_bridge = bridge

    def notify_dashboard_closed(self) -> None:
        """Show the tray notice that the app is still running."""
        if self._dashboard_close_notice_shown:
            return

        self._dashboard_close_notice_shown = True
        self._show_notification(tr('tray.dashboard_closed_notice'))

    def notify_helper_lost(self) -> None:
        """Say that Roblox may no longer be going through the proxy."""
        self._show_notification(tr('tray.macos_helper_lost'))

    def notify_reopen_launcher(self, name: str) -> None:
        """Say that a launcher has to close before it can be set up for Fleasion."""
        self._show_notification(tr('tray.reopen_launcher', client=name))

    def _show_notification(self, message: str) -> None:
        title = APP_METADATA.name
        if sys.platform == 'darwin' and self._macos_menu_bridge is not None:
            self._macos_menu_bridge.queue_notification(title, message)
            return
        icon_path = get_icon_path()

        if sys.platform.startswith('linux') and _is_xfce_desktop():
            if self._show_xfce_notification(title, message, icon_path):
                return

        if os.name != 'nt':
            if icon_path is not None:
                self.tray.showMessage(title, message, QIcon(str(icon_path)), 10000)
            else:
                self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.NoIcon, 10000)
            return

        if self._show_windows_notification(title, message, icon_path):
            return

        if icon_path is not None:
            self.tray.showMessage(title, message, QIcon(str(icon_path)), 10000)
        else:
            self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.NoIcon, 10000)

    def _show_xfce_notification(self, title: str, message: str, icon_path: Path | None) -> bool:
        """Show an app-owned notification so XFCE cannot apply unreadable colors."""
        try:
            self._create_xfce_notification(title, message, icon_path)
        except RuntimeError as exc:
            self._xfce_notification = None
            log_buffer.log('Tray', f'Failed to show XFCE notification: {exc}')
            return False
        else:
            return True

    def _create_xfce_notification(self, title: str, message: str, icon_path: Path | None) -> None:
        if self._xfce_notification is not None:
            self._xfce_notification.close()

        icon = QIcon(str(icon_path)) if icon_path is not None else QIcon()
        dark = QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
        notification = _XfceTrayNotification(title, message, icon, dark, 10000)
        notification.closed.connect(self._on_xfce_notification_closed)
        self._xfce_notification = notification
        notification.show_near_tray(self.tray.geometry())

    def _on_xfce_notification_closed(self, notification: object) -> None:
        if self._xfce_notification is notification:
            self._xfce_notification = None

    def _show_windows_notification(self, title: str, message: str, icon_path: Path | None) -> bool:
        """Show a silent Windows toast with the app icon and app identity."""
        app_id = self._ensure_notification_app_id()
        if not app_id:
            return False

        try:
            show_toast(app_id, title, message, icon_path)
        except (ImportError, OSError) as exc:
            log_buffer.log('Tray', f'Could not show a Windows notification: {exc}')
            return False
        return True

    def _ensure_notification_app_id(self) -> str | None:
        """Register and cache the AUMID used for Fleasion notifications."""
        if self._notification_app_id:
            return self._notification_app_id

        if os.name != 'nt':
            return None
        app_id = _NOTIFICATION_APP_ID
        icon_path = get_icon_path()

        try:
            if not _register_notification_app_id(app_id, icon_path):
                return None
        except OSError:
            return None

        self._notification_app_id = app_id
        return app_id

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """Handle tray icon activation (e.g., click)."""
        if reason == QSystemTrayIcon.ActivationReason.Trigger:  # Trigger is usually left-click
            # On macOS, clicking the menu-bar icon is how the user opens its
            # menu. Treating that click as a dashboard toggle makes a visible
            # dashboard disappear before the user can select a menu command.
            if sys.platform == 'darwin':
                return
            self._toggle_dashboard()

    def _show_delete_cache(self) -> None:
        """Show Delete Cache window."""
        window = DeleteCacheWindow()

        def remove_delete_cache(_obj: object | None = None) -> None:
            self._remove_window(window)

        window.destroyed.connect(remove_delete_cache)
        self.open_windows.append(window)
        self._apply_always_on_top_to_window(window)
        window.show()

    def _remove_window(self, window: QWidget) -> None:
        """Remove window from tracking list."""
        if window in self.open_windows:
            self.open_windows.remove(window)

    def _open_discord_server(self) -> None:
        """Open the Discord server invite in the default browser."""
        discord_url = (
            APP_METADATA.discord
            if APP_METADATA.discord.startswith(('http://', 'https://'))
            else f'https://{APP_METADATA.discord}'
        )
        QDesktopServices.openUrl(QUrl(discord_url))

    def copy_discord(self) -> None:
        """Copy Discord invite to clipboard."""

        QApplication.clipboard().setText(tr('ui.tray.https_value', value0=APP_METADATA.discord))

        top = QApplication.topLevelWidgets()
        parent = next((w for w in top if w.isVisible()), None)
        on_top = any(
            w.isVisible() and bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            for w in top
        )
        msg_box = QMessageBox(parent)
        if on_top:
            msg_box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        msg_box.setWindowTitle(tr('ui.tray.discord_invite_copied'))
        msg_box.setText(tr('ui.tray.discord_invite_copied_2'))
        msg_box.setInformativeText(tr('ui.tray.https_value', value0=APP_METADATA.discord))
        msg_box.setIcon(QMessageBox.Icon.Information)
        msg_box.exec()

    def open_kofi(self) -> None:
        """Open Ko-fi page in browser."""
        QDesktopServices.openUrl(QUrl(f'https://{APP_KOFI}'))

    def _save_for_relaunch(self) -> bool:
        """Write everything the next process reads, or report that it would start outdated."""
        time_tracker.save(self.app_config.state)
        try:
            self.app_config.file.flush()
        except OSError as exc:
            log_buffer.log('Restart', f'Not relaunching, settings could not be saved: {exc}')
            return False
        return True

    def restart_fleasion(self, *, as_admin: bool = False) -> bool | None:
        """Verified relaunch used when a setting change needs a new process.

        The current proxy remains alive until the final child owns the
        single-instance state and has established the configured proxy. This
        keeps import, elevation, and Hosts-mode startup failures transactional.
        """
        lifecycle = self.roblox_monitor.env_lifecycle if self.roblox_monitor is not None else None
        preserve_player = bool(
            self.app_config.settings.proxy_mode is ProxyMode.ENV
            and lifecycle is not None
            and lifecycle.owns_player
            and self.roblox_monitor is not None
            and self.roblox_monitor.is_player_running()
        )
        requires_admin = bool(
            sys.platform == 'win32'
            and (as_admin or self.app_config.settings.proxy_mode is not ProxyMode.ENV)
            and not _app_is_admin()
        )

        # The new process reads the settings file, so pending changes go first
        if not self._save_for_relaunch():
            return False
        try:
            restarted = restart_fleasion_normally(
                preserve_env_proxy_player=preserve_player,
                verify_startup=True,
                require_admin=requires_admin,
            )
        except RestartHandoffUncertain as exc:
            log_buffer.log('Restart', f'Replacement termination is uncertain: {exc}')
            return None
        if not restarted:
            log_buffer.log('Restart', 'Could not verify replacement Fleasion startup')
            return False
        self.exit_app(
            preserve_roblox=preserve_player,
            force_close_roblox=not preserve_player,
        )
        return True

    def exit_app(
        self,
        *,
        preserve_roblox: bool = False,
        force_close_roblox: bool = False,
    ) -> None:
        """Exit the application."""
        if getattr(self, '_exiting', False):
            return
        self._exiting = True
        self.cleanup_tray_icon()

        monitor = getattr(self, 'roblox_monitor', None)
        lifecycle = monitor.env_lifecycle if monitor is not None else None
        try:
            self._cleanup_exit_lifecycle(
                lifecycle,
                preserve_roblox=preserve_roblox,
                force_close_roblox=force_close_roblox,
            )
        except (OSError, RuntimeError) as exc:
            log_buffer.log('Launcher', f'Env Proxy Player exit cleanup failed: {exc}')

        # Player must be closed (or explicitly preserved) before its loopback
        # proxy disappears.
        try:
            self.proxy_master.stop()
        except (OSError, RuntimeError) as exc:
            log_buffer.log('Launcher', f'Proxy shutdown failed: {exc}')

        # Quit Qt app
        self.app.quit()

    def _cleanup_exit_lifecycle(
        self,
        lifecycle: EnvProxyLifecycleController | None,
        *,
        preserve_roblox: bool,
        force_close_roblox: bool,
    ) -> None:
        if (hotkeys := getattr(self, 'custom_fflag_hotkeys', None)) is not None:
            hotkeys.stop()
        if lifecycle is None:
            return
        if preserve_roblox:
            lifecycle.preserve_owned_player_for_restart()
        elif force_close_roblox or self.app_config.settings.close_env_proxy_roblox_on_exit:
            lifecycle.close_owned_player_for_exit()
        else:
            lifecycle.cancel()

    def cleanup_tray_icon(self) -> None:
        """Remove the tray icon before the Qt event loop exits."""
        if self._tray_cleaned_up:
            return

        self._tray_cleaned_up = True
        if watcher := getattr(self, '_linux_client_mismatch_watcher', None):
            watcher.stop()
        if mismatch_dialog := getattr(self, '_linux_client_mismatch_dialog', None):
            mismatch_dialog.close()
        if notification := getattr(self, '_xfce_notification', None):
            notification.close()
            self._xfce_notification = None
        try:
            self.tray.hide()
            self.tray.setContextMenu(None)  # pyright: ignore[reportArgumentType]
            self.tray.deleteLater()
            QApplication.processEvents()
        except RuntimeError as exc:
            log_buffer.log('Tray', f'Tray cleanup failed: {exc}')

    def update_status(self) -> None:
        """Update the status (called periodically or on proxy state change)."""
        self._update_tooltip()
