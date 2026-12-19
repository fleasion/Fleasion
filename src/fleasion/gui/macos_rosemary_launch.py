"""User-consented, non-blocking macOS Rosemary launch from the dashboard."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget

from fleasion.gui.macos_rosemary_dialogs import (
    RosemaryCloseNativeDialog,
    RosemaryDownloadConsentDialog,
    RosemaryDownloadProgressDialog,
    RosemaryLaunchProgressDialog,
)
from fleasion.localization import tr
from fleasion.utils.logging import log_buffer
from fleasion.utils.macos import desktop as platform_macos
from fleasion.utils.macos.rosemary import (
    gate as macos_rosemary_gate,
    updates as macos_rosemary_updates,
)
from fleasion.utils.macos.rosemary.installer import PinnedRuntimeError, installed_binary
from fleasion.utils.macos.rosemary.memory import active_session
lazy from fleasion.utils.macos.rosemary.launcher import launch_managed

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.config.app_config import AppConfig
    from fleasion.proxy.master import ProxyMaster


class ManagedRobloxLaunch(QObject):
    """Keep prompts and status updates on Qt's thread, and network I/O off it."""

    progress = Signal(str)
    download_progress = Signal(int, int)
    finished = Signal(bool, str)

    def __init__(
        self,
        parent: QWidget,
        app_config: AppConfig,
        proxy_master: ProxyMaster | None,
        *,
        framerate_cap: Callable[[], int] | None = None,
    ) -> None:
        super().__init__(parent)
        self._window = parent
        self._app_config = app_config
        self._proxy_master = proxy_master
        self._framerate_cap = framerate_cap
        self._busy = False
        self._pending_target: str | None = None
        self._pending_refresh: Callable[[], str] | None = None
        self._download_dialog: RosemaryDownloadProgressDialog | None = None
        self._launch_dialog: RosemaryLaunchProgressDialog | None = None
        self.progress.connect(self._show_progress)
        self.download_progress.connect(self._on_download_progress)
        self.finished.connect(self._on_finished)

    @property
    def busy(self) -> bool:
        return self._busy

    @Slot()
    def launch(self) -> None:
        """Launch Roblox from Fleasion's dashboard without a join target."""
        self.launch_target(None)

    def launch_target(  # ruff: ignore[too-many-return-statements]
        self, target: str | None, *, refresh_launch_uri: Callable[[], str] | None = None
    ) -> None:
        """Handle a Fleasion-initiated URI without registering an OS URL handler."""
        if not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            return
        if self._busy:
            return
        if (session := active_session()) is not None:
            QMessageBox.information(
                self._window,
                tr('macos_rosemary.title'),
                tr('macos_rosemary.already_running', pid=session.process.pid),
            )
            return
        if self._proxy_master is None and self._app_config.settings.proxy_features_enabled:
            QMessageBox.warning(
                self._window,
                tr('macos_rosemary.title'),
                tr('macos_rosemary.proxy_missing'),
            )
            return
        selected = macos_rosemary_updates.selected_build()
        download_needed = installed_binary(selected) is None
        if download_needed:
            if not selected.available:
                QMessageBox.warning(
                    self._window,
                    tr('macos_rosemary.title'),
                    tr('macos_rosemary.not_available'),
                )
                return
            if RosemaryDownloadConsentDialog(self._window).exec() != QDialog.DialogCode.Accepted:
                return
        if (
            platform_macos.is_roblox_running()
            and RosemaryCloseNativeDialog(self._window).exec() != QDialog.DialogCode.Accepted
        ):
            return
        self._busy = True
        self._pending_target = target
        self._pending_refresh = refresh_launch_uri
        if download_needed:
            self._download_dialog = RosemaryDownloadProgressDialog(self._window)
            self._download_dialog.show()
        else:
            self._launch_dialog = RosemaryLaunchProgressDialog(self._window)
            self._launch_dialog.show()
        self.progress.emit(tr('macos_rosemary.starting'))

        # Launching through Fleasion is the opt-in. Settings change only on the GUI
        # thread, so it's recorded here rather than by the launch worker
        self._app_config.settings.macos_rosemary_enabled = True
        threading.Thread(
            target=self._launch_in_worker, name='FleasionMacOSRosemary', daemon=True
        ).start()

    def _launch_in_worker(self) -> None:
        try:
            proxy_master = self._proxy_master
            if proxy_master is None and self._app_config.settings.proxy_features_enabled:
                msg = 'The Fleasion proxy is unavailable'
                raise PinnedRuntimeError(msg)
            launch_managed(
                self._app_config,
                proxy_master,
                announce=self.progress.emit,
                launch_uri=self._pending_target,
                refresh_launch_uri=self._pending_refresh,
                framerate_cap=self._framerate_cap,
                download_progress=(
                    lambda received, total: (
                        self.download_progress.emit(received, total if total is not None else -1)
                        if self._download_dialog is not None
                        else None
                    )
                ),
            )
        except (OSError, RuntimeError, ValueError, PinnedRuntimeError) as error:
            log_buffer.log('Launcher', f'Managed macOS Rosemary launch failed: {error}')
            self.finished.emit(False, str(error))  # ruff: ignore[boolean-positional-value-in-call]
        else:
            self.finished.emit(True, tr('macos_rosemary.success'))  # ruff: ignore[boolean-positional-value-in-call]

    @Slot(str)
    def _show_progress(self, message: str) -> None:
        log_buffer.log('Launcher', message)
        if self._launch_dialog is not None:
            self._launch_dialog.update_status(message)
        elif (
            self._download_dialog is not None
            and self._download_dialog.bar.maximum() == 100
            and self._download_dialog.bar.value() >= 100
        ):
            self._download_dialog.status.setText(message)
            self._download_dialog.bar.setRange(0, 0)

    @Slot(int, int)
    def _on_download_progress(self, received: int, total: int) -> None:
        if self._download_dialog is not None:
            self._download_dialog.update_bytes(received, total if total >= 0 else None)

    @Slot(bool, str)
    def _on_finished(self, success: bool, message: str) -> None:
        if self._launch_dialog is not None:
            self._launch_dialog.close()
            self._launch_dialog.deleteLater()
            self._launch_dialog = None
        if self._download_dialog is not None:
            self._download_dialog.close()
            self._download_dialog.deleteLater()
            self._download_dialog = None
        self._busy = False
        self._pending_target = None
        self._pending_refresh = None
        refresh_gate = getattr(self._window, 'set_proxy_features_enabled', None)
        if callable(refresh_gate):
            refresh_gate(self._app_config.settings.proxy_features_enabled)
        if success:
            log_buffer.log('Launcher', message)
        else:
            QMessageBox.warning(self._window, tr('macos_rosemary.launch_failed'), message)


def launch_from_feature(
    widget: QWidget, target: str, *, refresh_launch_uri: Callable[[], str] | None = None
) -> bool:
    """Launch a user-selected Roblox URI inside the managed guest, not the host."""
    if not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
        QMessageBox.warning(
            widget,
            tr('macos_rosemary.title'),
            'Roblox launching through Fleasion-managed Rosemary is not available in this build.',
        )
        return False
    controller = getattr(widget.window(), '_macos_rosemary_launch', None)
    if not isinstance(controller, ManagedRobloxLaunch):
        QMessageBox.warning(
            widget,
            tr('macos_rosemary.title'),
            'The managed Roblox launcher is not ready. Use the Fleasion launch button.',
        )
        return False
    if controller.busy:
        log_buffer.log('Launcher', 'Managed Roblox launch already in progress')
        return False
    controller.launch_target(target, refresh_launch_uri=refresh_launch_uri)
    return controller.busy
