"""Dashboard: the main window, which holds every tab."""

from __future__ import annotations

import contextlib
import sys
from functools import partial
from typing import TYPE_CHECKING, Literal, cast, override

from PySide6.QtCore import QByteArray, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QKeyEvent, QKeySequence, QPaintEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from fleasion.appearance import ACCENT_KEYS, COLOR_MODES, STYLES
from fleasion.config.types import ProxyMode
from fleasion.gui.appearance_controls import choice_label
from fleasion.gui.cache_viewer.tab import CacheViewerTab
from fleasion.localization import tr
from fleasion.utils import log_buffer
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.utils.qt.gui_work import GuiWork
from fleasion.widgets.dialog_defaults import mark_main_window
from fleasion.widgets.window_size import largest_opening_size

from . import command_palette, glass
from .command_palette import Command
from .modifications_tab import ModificationsTab
from .proxy_gate import ProxyGate
from .proxy_tab import ProxyTrafficTab
from .rando_stuff_tab import RandoStuffTab
from .replacer_tab import ReplacerTab
from .settings_tab import SettingsTab
from .subplace_joiner_tab import SubplaceJoinerTab
from .theme import ThemeManager
lazy from . import delete_cache
lazy from .macos_rosemary_launch import ManagedRobloxLaunch

if TYPE_CHECKING:
    from collections.abc import Generator

    from fleasion.app.roblox_monitor import RobloxExitMonitor
    from fleasion.app.tray import SystemTray
    from fleasion.config.app_config import AppConfig
    from fleasion.gui.hotkeys.types import CustomFFlagHotkeyController
    from fleasion.modifications.manager import ModificationManager
    from fleasion.proxy.master import ProxyMaster

_DEFAULT_WINDOW_SIZE = QSize(1280, 800)
_MIN_WINDOW_SIZE = QSize(920, 600)


class DashboardWindow(QDialog):
    """Fleasion's main window, with a tab for each feature."""

    first_painted = Signal()

    def __init__(  # ruff: ignore[too-many-positional-parameters]
        self,
        app_config: AppConfig,
        proxy_master: ProxyMaster | None = None,
        mod_manager: ModificationManager | None = None,
        roblox_monitor: RobloxExitMonitor | None = None,
        system_tray: SystemTray | None = None,
        hotkey_controller: CustomFFlagHotkeyController | None = None,
    ) -> None:
        super().__init__()
        self.setAutoFillBackground(True)

        # A dialog only for Qt's convenience; no button is the default Enter presses
        mark_main_window(self)

        self.app_config = app_config
        self.proxy_master = proxy_master
        self._mod_manager = mod_manager
        self.roblox_monitor = roblox_monitor
        self._system_tray = system_tray
        self._hotkey_controller = hotkey_controller
        self._preload = GuiWork(self)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._preload.cancel)
        self._first_paint = False
        self._closed = False
        self._restart_queued = False
        self._cache_viewer_tab: CacheViewerTab | None = None
        self._settings_tab: SettingsTab | None = None
        self._pending_open_settings_tab = False
        self._rando_stuff_tab: RandoStuffTab | None = None
        self._subplace_tab: SubplaceJoinerTab | None = None
        self._registered_module_interceptors: list[RandoStuffTab | SubplaceJoinerTab] = []
        self._tab_pages: dict[str, QWidget] = {}
        self._tab_indices: dict[str, int] = {}
        self._proxy_gates: list[ProxyGate] = []
        self._env_proxy_gates: list[ProxyGate] = []

        self.setWindowTitle(tr('ui.gui.replacer_config.dashboard'))
        self._apply_default_size()
        if sys.platform == 'darwin':
            self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)

        # Set window flags to allow minimize/maximize
        flags = (
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        # Apply always on top if enabled
        if self.app_config.settings.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        glass.theme.prepare(self)

        self._setup_ui()

        # Restore geometry
        geometry_hex = self.app_config.layout.window_geometry
        if geometry_hex:
            self.restoreGeometry(QByteArray.fromHex(geometry_hex.encode('utf-8')))

    def _apply_default_size(self) -> None:
        largest = largest_opening_size(self)
        self.setMinimumSize(_MIN_WINDOW_SIZE.boundedTo(largest))
        self.resize(_DEFAULT_WINDOW_SIZE.boundedTo(largest))

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not self._first_paint and not self._closed:
            self._first_paint = True
            self.first_painted.emit()
            self._preload.start(self._preload_tabs())

    def _queue_restart(self) -> None:
        if self._system_tray is None or self._restart_queued:
            return
        self._restart_queued = True
        # Restarting tears this window down, so leave the shortcut's handler first
        QTimer.singleShot(0, self, self._restart_fleasion)

    def _restart_fleasion(self) -> None:
        if self._system_tray is None:
            return
        # A successful restart exits this process; only a failure comes back here
        result = self._system_tray.restart_fleasion()
        if result is True:
            return
        self._restart_queued = False
        QMessageBox.warning(
            self,
            tr('ui.gui.dashboard.restart_failed_title'),
            tr('ui.gui.dashboard.restart_failed'),
        )

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Keep a stray Escape from dismissing the dashboard.

        QDialog treats Escape as reject(), which hides this main window and
        leaves Fleasion running with nothing on screen.
        """
        if event.key() == Qt.Key.Key_Escape and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            event.accept()
            return
        super().keyPressEvent(event)

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        """Save window geometry on close."""
        self._closed = True
        self._preload.cancel()
        if self._cache_viewer_tab is not None:
            self._cache_viewer_tab.shutdown()
        self.app_config.layout.window_geometry = bytes(self.saveGeometry().toHex().data()).decode(
            'utf-8'
        )
        self._unregister_module_interceptors()
        if (
            self._system_tray is not None
            and self._system_tray.app_config.settings.close_to_tray
            and not self._system_tray.exiting
        ):
            with contextlib.suppress(Exception):
                self._system_tray.notify_dashboard_closed()
        super().closeEvent(event)

    def _unregister_module_interceptors(self) -> None:
        if self.proxy_master is None:
            return
        self.proxy_master.joined_games.listener = None
        for module in self._registered_module_interceptors:
            try:
                self.proxy_master.unregister_module_interceptor(module)
            except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
                log_buffer.log('Proxy', f'Failed to unregister dashboard interceptor: {exc}')
        self._registered_module_interceptors = []

    def _setup_ui(self) -> None:
        """Setup the UI with tabs."""
        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 0)

        # Create tab widget
        self.tab_widget = QTabWidget()
        self.tab_widget.setObjectName('DashboardTabs')

        # Create Replacer tab
        self._macos_rosemary_launch = self._create_macos_rosemary_launch()
        self.replacer_tab = ReplacerTab(
            self.app_config,
            launch_roblox=(
                self._macos_rosemary_launch.launch
                if self._macos_rosemary_launch is not None
                else None
            ),
        )
        self.tab_widget.addTab(self.replacer_tab, tr('ui.gui.replacer_config.replacer'))

        # Reserve the final tab order without constructing hidden pages
        names: list[tuple[str, str]] = []
        if self.proxy_master is not None:
            names.append(('scraper', tr('ui.gui.replacer_config.scraper')))
        if self._mod_manager is not None:
            names.append(('modifications', tr('ui.gui.replacer_config.modifications')))
        names.extend(
            (
                ('subplace_joiner', tr('ui.gui.replacer_config.subplace_joiner')),
                ('miscellaneous', tr('ui.gui.replacer_config.miscellaneous')),
                ('proxy', tr('ui.gui.replacer_config.proxy')),
                ('settings', tr('ui.gui.replacer_config.settings')),
            )
        )
        for name, title in names:
            page = QWidget(self.tab_widget)
            QVBoxLayout(page).setContentsMargins(0, 0, 0, 0)
            self._tab_pages[name] = page
            wrapper = page
            if name == 'subplace_joiner':
                wrapper = self._proxy_required(page)
            elif name == 'proxy':
                wrapper = self._env_proxy_required(page)
            index = self.tab_widget.addTab(wrapper, title)
            self._tab_indices[name] = index
            self.tab_widget.setTabEnabled(index, False)  # ruff: ignore[boolean-positional-value-in-call]

        main_layout.addWidget(self.tab_widget)

        self.setLayout(main_layout)
        self.set_proxy_features_enabled(self.app_config.settings.proxy_features_enabled)

        escape_shortcut = QShortcut(QKeySequence('Escape'), self)
        escape_shortcut.activated.connect(self.close)

        # Qt reads Ctrl as Command on macOS
        restart_shortcut = QShortcut(QKeySequence('Ctrl+R'), self)
        restart_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        restart_shortcut.setAutoRepeat(False)
        restart_shortcut.activated.connect(self._queue_restart)

        self._command_palette = command_palette.install(self, self._palette_commands)
        glass.theme.configure(self.app_config.settings)
        glass.theme.attach(self)

    def _create_macos_rosemary_launch(self) -> ManagedRobloxLaunch | None:
        """Create the managed Roblox launcher, which other tabs find on their window."""
        if sys.platform != 'darwin' or not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            return None
        return ManagedRobloxLaunch(
            self,
            self.app_config,
            self.proxy_master,
            framerate_cap=(
                self._mod_manager.managed_framerate_cap if self._mod_manager is not None else None
            ),
        )

    def refresh_configs_from_disk(self) -> None:
        """Refresh config controls after an external config-folder change."""
        self.replacer_tab.refresh_configs_from_disk()

    def _install_tab(self, name: str, widget: QWidget, *, enabled: bool = True) -> None:
        page = self._tab_pages[name]
        layout = cast('QVBoxLayout', page.layout())
        layout.addWidget(widget)
        self.tab_widget.setTabEnabled(self._tab_indices[name], enabled)
        glass.chrome.sync_dashboard_tabs(self)
        self.set_proxy_features_enabled(self.app_config.settings.proxy_features_enabled)
        if name == 'settings' and self._pending_open_settings_tab:
            self.open_settings_tab()

    def open_settings_tab(self) -> None:
        """Navigate to Settings, including while dashboard tabs are still loading."""
        self._pending_open_settings_tab = True
        if self._settings_tab is None:
            return
        index = self._tab_indices['settings']
        if self.tab_widget.isTabEnabled(index):
            self.tab_widget.setCurrentIndex(index)
            self._pending_open_settings_tab = False

    def _preload_tabs(self) -> Generator[None]:
        config = self.app_config
        # The account selector feeds the joiner, so construct it first
        rando_tab = RandoStuffTab(
            parent=self._tab_pages['miscellaneous'],
            app_config=config,
            proxy_master=self.proxy_master,
            defer_setup=True,
        )
        yield from rando_tab.build_ui()
        self._rando_stuff_tab = rando_tab
        self._install_tab('miscellaneous', self._rando_stuff_tab)
        if self.proxy_master is not None:
            self.proxy_master.register_module_interceptor(self._rando_stuff_tab)
            self._registered_module_interceptors.append(self._rando_stuff_tab)
        yield
        subplace_tab = SubplaceJoinerTab(
            rando_tab=self._rando_stuff_tab,
            parent=self._tab_pages['subplace_joiner'],
            defer_setup=True,
            proxy_master=self.proxy_master,
        )
        yield from subplace_tab.build_ui()
        self._subplace_tab = subplace_tab
        self._rando_stuff_tab.selected_account_changed.connect(
            self._subplace_tab.set_selected_account
        )
        self._install_tab('subplace_joiner', self._subplace_tab)
        if self.proxy_master is not None:
            self.proxy_master.register_module_interceptor(self._subplace_tab)
            self._registered_module_interceptors.append(self._subplace_tab)
        yield
        self._proxy_traffic_tab = ProxyTrafficTab(
            config.settings,
            parent=self._tab_pages['proxy'],
            proxy_master=self.proxy_master,
            layout=config.layout,
        )
        self._install_tab('proxy', self._proxy_traffic_tab)
        yield
        settings_tab = SettingsTab(
            config,
            system_tray=self._system_tray,
            parent=self._tab_pages['settings'],
            defer_setup=True,
        )
        yield from settings_tab.build_ui()
        self._settings_tab = settings_tab
        self._install_tab('settings', self._settings_tab)
        yield
        if self.proxy_master is not None:
            cache_tab = self._create_cache_tab()
            yield from cache_tab.build_ui()
            self._follow_cache_display(cache_tab)
            self._cache_viewer_tab = cache_tab
            cache_tab.initial_population_finished.connect(self._enable_scraper_tab)
            self._install_tab('scraper', cache_tab, enabled=cache_tab.initial_population_ready)
            yield
        if self._mod_manager is not None:
            tab = ModificationsTab(
                self._mod_manager,
                self.roblox_monitor,
                app_config=config,
                proxy_master=self.proxy_master,
                hotkey_controller=self._hotkey_controller,
                parent=self._tab_pages['modifications'],
                defer_setup=True,
            )
            yield from tab.build_ui()
            self._rando_stuff_tab.selected_account_changed.connect(
                tab.invalidate_profile_picture_preview
            )
            self._install_tab('modifications', tab)

    def _open_palette_tab(self, index: int) -> None:
        """Do not navigate to a tab disabled during asynchronous initialization."""
        if 0 <= index < self.tab_widget.count() and self.tab_widget.isTabEnabled(index):
            self.tab_widget.setCurrentIndex(index)

    def _palette_commands(self) -> list[Command]:
        """Everything the Ctrl+K palette can do from the dashboard."""
        config = self.app_config
        replacer = self.replacer_tab
        go_to = tr('ui.gui.command_palette.kind_go_to')
        commands = [
            Command(
                self.tab_widget.tabText(index),
                go_to,
                partial(self._open_palette_tab, index),
            )
            for index in range(self.tab_widget.count())
            if self.tab_widget.isTabEnabled(index)
        ]
        for name in config.profiles.names():
            enabled = config.profiles.is_enabled(name)
            commands.append(
                Command(
                    name,
                    tr('ui.gui.command_palette.kind_disable')
                    if enabled
                    else tr('ui.gui.command_palette.kind_enable'),
                    partial(replacer.set_config_enabled, name, not enabled),
                    hint=tr('ui.gui.command_palette.hint_on')
                    if enabled
                    else tr('ui.gui.command_palette.hint_off'),
                )
            )
        appearance_choices: list[tuple[str, tuple[str, ...], str]] = [
            ('style', STYLES, tr('settings.appearance.style')),
            ('color_mode', COLOR_MODES, tr('settings.appearance.color_mode')),
            ('accent', ACCENT_KEYS, tr('settings.appearance.accent')),
        ]
        for key, choices, label in appearance_choices:
            commands.extend(
                Command(
                    choice_label(name),
                    label,
                    partial(
                        ThemeManager.set_preference,
                        config.settings,
                        cast("Literal['style', 'color_mode', 'accent']", key),
                        name,
                    ),
                )
                for name in choices
            )
        kind_action = tr('ui.gui.command_palette.kind_action')
        actions = (
            (tr('ui.gui.conflicts.palette'), replacer.conflict_badge.show_dialog),
            (tr('ui.gui.delete_cache.clear_cache'), delete_cache.show_delete_cache_window),
            (tr('ui.gui.replacer_config.open_configs'), replacer.open_configs_folder),
            (tr('ui.gui.replacer_config.scraped_games'), replacer.open_prejsons_browser),
            (tr('ui.gui.replacer_config.undo_ctrl_z'), replacer.undo),
            (tr('ui.gui.command_palette.action_redo'), replacer.redo),
            (tr('ui.gui.replacer_config.keybinds'), replacer.show_keybinds_help),
        )
        commands.extend(Command(title, kind_action, run) for title, run in actions)
        return commands

    def _proxy_required(self, widget: QWidget) -> ProxyGate:
        gate = ProxyGate(widget, parent=self.tab_widget)
        self._proxy_gates.append(gate)
        return gate

    def _env_proxy_required(self, widget: QWidget) -> ProxyGate:
        gate = ProxyGate(
            widget,
            message=tr('replacer.proxy_gate.env_mode_required'),
            parent=self.tab_widget,
        )
        self._env_proxy_gates.append(gate)
        return gate

    def _env_proxy_effective_enabled(self) -> bool:
        return bool(
            self.app_config.settings.proxy_features_enabled
            and self.app_config.settings.proxy_mode is ProxyMode.ENV
        )

    def refresh_env_proxy_gate(self) -> None:
        enabled = self._env_proxy_effective_enabled()
        for gate in self._env_proxy_gates:
            gate.set_proxy_enabled(enabled)

    def set_cache_scraper_enabled(self, *, enabled: bool) -> None:
        if self._settings_tab is not None:
            self._settings_tab.set_cache_scraper_enabled(enabled)
        if self._cache_viewer_tab is not None:
            self._cache_viewer_tab.set_cache_scraper_enabled(enabled)

    def set_proxy_features_enabled(self, enabled: bool) -> None:
        # On macOS, users may edit profiles before their first managed launch
        editable = enabled or (
            sys.platform == 'darwin' and macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
        )
        self.replacer_tab.set_proxy_features_enabled(editable)
        for gate in self._proxy_gates:
            gate.set_proxy_enabled(editable)
        if self._cache_viewer_tab is not None:
            self._cache_viewer_tab.set_proxy_features_enabled(enabled)
        if self._rando_stuff_tab is not None:
            self._rando_stuff_tab.set_proxy_features_enabled(enabled)
        self.refresh_env_proxy_gate()

    def _enable_scraper_tab(self) -> None:
        enabled = True
        self.tab_widget.setTabEnabled(self._tab_indices['scraper'], enabled)
        glass.chrome.sync_dashboard_tabs(self)

    def _create_cache_tab(self) -> CacheViewerTab:
        """Create the cache viewer tab."""
        if self.proxy_master is None:
            msg = 'cache tab requires proxy master'
            raise RuntimeError(msg)
        tab = CacheViewerTab(
            self.proxy_master.cache_manager,
            self.proxy_master.cache_scraper,
            self._tab_pages['scraper'],
            self.app_config.settings,
            layout=self.app_config.layout,
            defer_setup=True,
        )
        # Send-to-Replacer fills in this tab's entry fields
        tab.replacer_tab = self.replacer_tab
        return tab

    def _follow_cache_display(self, tab: CacheViewerTab) -> None:
        """Keep the built cache tab's name and creator columns in step with their settings."""
        settings = self.app_config.settings

        def show_names() -> None:
            tab.set_show_names(settings.show_names)

        def show_creator_id() -> None:
            tab.set_show_creator_id(settings.show_creator_id)

        settings.follow(tab, 'show_names', slot=show_names)
        settings.follow(tab, 'show_creator_id', slot=show_creator_id)

        # Catch up on a change made while the tab was still being built; each
        # redraws only if its value differs from what the tab shows
        show_names()
        show_creator_id()
