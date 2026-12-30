"""Help Windows users fix a Roblox launch permission mismatch."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from fleasion.app.dialogs.common import visible_parent_widget, window_handle
from fleasion.app.elevation import is_admin
from fleasion.localization import tr
from fleasion.utils.windows import desktop, player_elevation

if TYPE_CHECKING:
    from pathlib import Path


def show_player_warning(path: Path, *, restart_failed: bool) -> bool:
    """Return True only when the user requests an administrator restart."""
    dialog = QDialog(visible_parent_widget())
    dialog.setWindowTitle(tr('app.administrator_permission_required'))
    layout = QVBoxLayout(dialog)
    reason = tr('app.player_admin.failed') if restart_failed else tr('app.player_admin.running')
    page = tr('app.player_admin.page')
    steps = tr('app.player_admin.steps', page=page)
    text = reason + '\n\n' + steps
    message = QLabel(text)
    message.setTextFormat(Qt.TextFormat.PlainText)
    message.setWordWrap(True)
    message.setMinimumWidth(410)
    layout.addWidget(message)
    status = QLabel()
    status.setTextFormat(Qt.TextFormat.PlainText)
    status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    status.setWordWrap(True)
    status.hide()
    layout.addWidget(status)
    buttons = QHBoxLayout()
    layout.addLayout(buttons)

    def properties() -> None:
        if not player_elevation.open_properties(path, window_handle(dialog), page):
            status.setText(str(path))
            status.show()

    def restart() -> None:
        if desktop.is_roblox_running():
            status.setText(tr('app.player_admin.close'))
            status.show()
            return
        dialog.accept()

    if not is_admin():
        admin = QPushButton(tr('app.player_admin.restart'))
        admin.clicked.connect(restart)
        buttons.addWidget(admin)
    buttons.addStretch()
    show = QPushButton(tr('app.player_admin.open'))
    show.clicked.connect(properties)
    buttons.addWidget(show)
    cancel = QPushButton(tr('app.cancel'))
    cancel.clicked.connect(dialog.reject)
    buttons.addWidget(cancel)
    show.setDefault(True)
    return dialog.exec() == QDialog.DialogCode.Accepted
