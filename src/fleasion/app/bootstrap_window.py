"""UI-first bootstrap tray/window and background core module loader."""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMenu,
    QProgressBar,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from fleasion.localization import tr
from fleasion.startup_errors import report_blocked_startup

if TYPE_CHECKING:
    from types import ModuleType

_ICON_FILENAME = 'fleasionlogoHR.icns' if sys.platform == 'darwin' else 'fleasionlogoHR.ico'


def _fast_settings_path() -> Path | None:
    """Locate ``settings.json`` using only stdlib so heavy packages stay unloaded."""
    if sys.platform == 'win32':
        local_appdata = os.environ.get('LOCALAPPDATA')
        if not local_appdata:
            return None
        return Path(local_appdata) / 'Fleasion' / 'settings.json'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'Fleasion' / 'settings.json'
    xdg = os.environ.get('XDG_CONFIG_HOME')
    base = Path(xdg) if xdg else Path.home() / '.config'
    return base / 'Fleasion' / 'settings.json'


def _should_start_minimized_to_tray() -> bool:
    """Return True when launch should stay in the system tray while core loads."""
    if '--no-dashboard' in sys.argv[1:]:
        return True
    settings_path = _fast_settings_path()
    if settings_path is None or not settings_path.is_file():
        return False
    try:
        data = json.loads(settings_path.read_text(encoding='utf-8'))
    except OSError, ValueError:
        return False
    if isinstance(data, dict):
        settings = data.get('settings')
        source = settings if isinstance(settings, dict) else data
        if 'show_bootstrap_window' in source and not bool(source['show_bootstrap_window']):
            return True
        if 'open_dashboard_on_launch' in source:
            return not bool(source['open_dashboard_on_launch'])
    return False


def _bootstrap_icon() -> QIcon:
    """Load the bundled Fleasion icon directly without importing utils."""
    icon_path = Path(__file__).resolve().parent.parent / _ICON_FILENAME
    if icon_path.is_file():
        return QIcon(str(icon_path))
    return QIcon()


class CoreLoaderWorker(QThread):
    """Import heavy Fleasion backend modules off the Qt GUI thread."""

    status_changed = Signal(str)
    core_ready = Signal(object)
    core_failed = Signal(object)

    def run(self) -> None:
        """Prioritize the proxy stack first, then load ``fleasion.app.core``."""
        try:
            self.status_changed.emit(tr('app.bootstrap.loading_proxy'))
            importlib.import_module('fleasion.proxy.master')  # ruff: ignore[banned-api] - Background thread load
            self.status_changed.emit(tr('app.loading_core_scripts'))
            core_module = importlib.import_module('fleasion.app.core')  # ruff: ignore[banned-api] - Background thread load
        except (ImportError, OSError, RuntimeError) as exc:
            self.core_failed.emit(exc)
            return
        self.core_ready.emit(core_module)


class BootstrapWindow(QMainWindow):
    """Lightweight startup window shown on demand or when opening dashboard on launch."""

    def __init__(self, icon: QIcon | None = None) -> None:
        super().__init__()
        self.setWindowTitle('Fleasion')
        resolved_icon = icon if icon is not None else _bootstrap_icon()
        if not resolved_icon.isNull():
            self.setWindowIcon(resolved_icon)
        self.setMinimumSize(420, 120)
        self.resize(440, 140)

        central = QWidget(self)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        self.status_label = QLabel(tr('app.loading_core_scripts'), central)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar(central)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress_bar)

        self.setCentralWidget(central)

    def set_status(self, message: str) -> None:
        """Update the visible loading status message."""
        self.status_label.setText(message)

    def set_ready(self) -> None:
        """Mark initialization complete before handing off to the full app."""
        self.status_label.setText(tr('app.bootstrap.ready'))
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(1)

    def set_error(self, message: str) -> None:
        """Surface a backend loading failure inside the bootstrap window."""
        self.status_label.setText(message)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)


class BootstrapTray(QSystemTrayIcon):
    """Minimal tray icon shown immediately while core scripts load in the background."""

    def __init__(self, icon: QIcon, window: BootstrapWindow) -> None:
        super().__init__(icon, parent=window)
        self._window = window
        self.setToolTip(f'Fleasion — {tr("app.loading_core_scripts")}')

        menu = QMenu(window)
        self.status_action = menu.addAction(tr('app.loading_core_scripts'))
        self.status_action.setEnabled(False)
        menu.addSeparator()
        show_action = menu.addAction('Show Status')
        show_action.triggered.connect(self._show_status_window)
        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _show_status_window(self) -> None:
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self._show_status_window()

    def set_status(self, message: str) -> None:
        """Update tray tooltip and menu status text."""
        self.status_action.setText(message)
        self.setToolTip(f'Fleasion — {message}')


def run_ui_first_boot() -> None:
    """Pop the tray (and optionally window) immediately while core loads in a worker thread."""
    existing_app = QApplication.instance()
    app = existing_app if isinstance(existing_app, QApplication) else QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    icon = _bootstrap_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    start_minimized = _should_start_minimized_to_tray()
    window = BootstrapWindow(icon=icon)

    tray: BootstrapTray | None = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = BootstrapTray(icon, window)
        tray.show()

    # Only show the status window when the user does not start minimized to tray
    if not start_minimized:
        window.show()
    app.processEvents()

    worker = CoreLoaderWorker(parent=window)
    loaded_core: dict[str, ModuleType | None] = {'module': None}
    load_error: dict[str, Exception | None] = {'exc': None}

    def _on_status(message: str) -> None:
        window.set_status(message)
        if tray is not None:
            tray.set_status(message)

    def _on_ready(core_module: object) -> None:
        loaded_core['module'] = core_module  # type: ignore[assignment]
        window.set_ready()
        if tray is not None:
            tray.hide()
        window.close()
        app.exit(0)

    def _on_failed(exc: object) -> None:
        error = exc if isinstance(exc, Exception) else RuntimeError(str(exc))
        load_error['exc'] = error
        msg = tr('app.bootstrap.load_failed', error=str(error))
        window.set_error(msg)
        if tray is not None:
            tray.set_status(msg)
        window.show()
        app.exit(1)

    worker.status_changed.connect(_on_status)
    worker.core_ready.connect(_on_ready)
    worker.core_failed.connect(_on_failed)
    worker.start()

    app.exec()
    worker.wait()

    if load_error['exc'] is not None:
        exc = load_error['exc']
        if isinstance(exc, (ImportError, OSError)) and report_blocked_startup(exc):
            sys.exit(1)
        raise exc

    core_module = loaded_core['module']
    if core_module is None:
        sys.exit(1)

    core_module.run_application()
