"""Non-blocking, opt-in Rosemary compatibility updates at macOS startup."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QWidget

from fleasion.localization import tr
from fleasion.utils import macos_rosemary_gate, macos_rosemary_installer, macos_rosemary_updates
from fleasion.utils.logging import log_buffer
from fleasion.utils.macos_rosemary_memory import active_session

if TYPE_CHECKING:
    from fleasion.utils.macos_rosemary_updates import VerifiedUpdate


class RosemaryUpdateChecker(QObject):
    """Check once per app session, then offer an optional verified update."""

    found = Signal(object)
    installed = Signal(bool, str)

    def __init__(self, parent: QWidget | QApplication) -> None:
        super().__init__(parent)
        self._parent = parent
        self._busy = False
        self._candidate: VerifiedUpdate | None = None
        self._progress: QProgressDialog | None = None
        self.found.connect(self._on_found)
        self.installed.connect(self._on_installed)

    def start(self) -> None:
        """Run a single startup check, without blocking Qt's event loop."""
        if self._busy or not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
            return
        self._busy = True
        threading.Thread(
            target=self._check_worker, name='FleasionRosemaryUpdateCheck', daemon=True
        ).start()

    def _check_worker(self) -> None:
        try:
            latest = macos_rosemary_updates.fetch_latest()
            if macos_rosemary_updates.available_update(latest):
                self.found.emit(latest)
        except (OSError, ValueError, RuntimeError) as exc:
            log_buffer.log('RosemaryUpdater', f'Optional update check unavailable: {exc}')

    @Slot(object)
    def _on_found(self, value: object) -> None:
        if self._candidate is not None:
            return
        latest = cast('VerifiedUpdate', value)
        if not macos_rosemary_updates.available_update(latest):
            return
        self._candidate = latest
        self._prompt_when_ready()

    def _prompt_when_ready(self) -> None:
        if QApplication.activeModalWidget() is not None:
            QTimer.singleShot(400, self._prompt_when_ready)
            return
        latest = self._candidate
        self._candidate = None
        if latest is None:
            return
        if active_session() is not None:
            log_buffer.log(
                'RosemaryUpdater',
                'Roblox is running; defer update reminder until next Fleasion startup',
            )
            return
        parent = self._visible_parent()
        previous = macos_rosemary_updates.selected_build()
        dialog = QMessageBox(parent)
        dialog.setWindowTitle(tr('macos_rosemary.update_title'))
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setText(tr('macos_rosemary.update_message'))
        details = tr(
            'macos_rosemary.update_details',
            previous=previous.source_commit[:12],
            source=latest.pin.source_commit[:12],
        )
        dialog.setInformativeText(details.replace(r'\n', '\n'))
        update_button = dialog.addButton(
            tr('macos_rosemary.update_now'), QMessageBox.ButtonRole.AcceptRole
        )
        dialog.addButton(tr('macos_rosemary.update_later'), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(update_button)
        dialog.exec()
        if dialog.clickedButton() != update_button:
            log_buffer.log('RosemaryUpdater', 'User postponed the optional Rosemary update')
            return
        self._start_install(latest)

    def _visible_parent(self) -> QWidget | None:
        if isinstance(self._parent, QWidget):
            return self._parent
        return next(
            (widget for widget in QApplication.topLevelWidgets() if widget.isVisible()), None
        )

    def _start_install(self, latest: VerifiedUpdate) -> None:
        self._progress = QProgressDialog(
            tr('macos_rosemary.update_installing'), '', 0, 0, self._visible_parent()
        )
        self._progress.setWindowTitle(tr('macos_rosemary.update_title'))
        self._progress.setCancelButton(None)
        self._progress.setMinimumDuration(0)
        self._progress.show()
        threading.Thread(
            target=self._install_worker,
            args=(latest,),
            name='FleasionRosemaryUpdateInstall',
            daemon=True,
        ).start()

    def _install_worker(self, latest: VerifiedUpdate) -> None:
        try:
            macos_rosemary_installer.install_pinned_runtime(latest.pin)
            macos_rosemary_updates.select_installed_update(latest)
        except (OSError, ValueError, RuntimeError) as exc:
            log_buffer.log('RosemaryUpdater', f'Rosemary update installation failed: {exc}')
            self.installed.emit(False, str(exc))  # ruff: ignore[boolean-positional-value-in-call]
        else:
            log_buffer.log(
                'RosemaryUpdater',
                f'Installed verified Rosemary {latest.pin.source_commit[:12]}; used on next launch',
            )
            self.installed.emit(True, tr('macos_rosemary.update_success'))  # ruff: ignore[boolean-positional-value-in-call]

    @Slot(bool, str)
    def _on_installed(self, success: bool, message: str) -> None:
        if self._progress is not None:
            self._progress.close()
            self._progress.deleteLater()
            self._progress = None
        parent = self._visible_parent()
        if success:
            QMessageBox.information(parent, tr('macos_rosemary.update_title'), message)
        else:
            QMessageBox.warning(parent, tr('macos_rosemary.update_failed'), message)


_active_checkers: set[RosemaryUpdateChecker] = set()


def start_rosemary_update_check(parent: QWidget | QApplication) -> RosemaryUpdateChecker:
    """Schedule one background update check after the macOS startup dialogs."""
    checker = RosemaryUpdateChecker(parent)
    _active_checkers.add(checker)
    parent.destroyed.connect(lambda: _active_checkers.discard(checker))
    QTimer.singleShot(6000, checker.start)
    return checker
