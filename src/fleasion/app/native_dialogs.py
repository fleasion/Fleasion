"""The desktop's own file dialogs on Linux, through the XDG desktop portal.

Qt always has native file dialogs on Windows and macOS. On Linux the bundled Qt
has none for most desktops and shows its own widget dialog. Its portal platform
theme opens the desktop's dialog, and leaves everything else, such as colors,
fonts and icons, to the theme Qt would have picked without it.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, Qt
lazy from PySide6.QtDBus import QDBusConnection, QDBusMessage, QDBusPendingCallWatcher

from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

_PORTAL_SERVICE = 'org.freedesktop.portal.Desktop'
_PORTAL_PATH = '/org/freedesktop/portal/desktop'
_FILE_CHOOSER = 'org.freedesktop.portal.FileChooser'


def application_arguments(argv: list[str]) -> list[str]:
    """The arguments to create the application with, selecting the portal theme on Linux.

    An argument rather than ``QT_QPA_PLATFORMTHEME``, which Roblox clients
    started from here would inherit.
    """
    if not sys.platform.startswith('linux'):
        return argv
    return [*argv, '-platformtheme', 'xdgdesktopportal']


def use_portal_when_available(app: QApplication) -> None:
    """Switch to the portal's file dialogs once it answers.

    Without a working portal Qt would show nothing and report a cancelled
    dialog, so its widget dialog stays until the portal is known to work.
    """
    if not sys.platform.startswith('linux'):
        return
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, on=True)

    message = QDBusMessage.createMethodCall(
        _PORTAL_SERVICE, _PORTAL_PATH, 'org.freedesktop.DBus.Properties', 'Get'
    )
    message.setArguments([_FILE_CHOOSER, 'version'])
    watcher = QDBusPendingCallWatcher(QDBusConnection.sessionBus().asyncCall(message), app)

    def answered(call: QDBusPendingCallWatcher) -> None:
        if call.isError():
            log_buffer.log(
                'Dialogs', f'No desktop file dialogs, using Qt: {call.error().message()}'
            )
        else:
            QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, on=False)
        call.deleteLater()

    watcher.finished.connect(answered)
