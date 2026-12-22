"""Windows toast notifications, sent through the Windows Runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET  # ruff: ignore[suspicious-xml-etree-import] - Only builds XML

lazy from winrt.windows.data.xml.dom import XmlDocument  # pyright: ignore[reportMissingModuleSource]
lazy from winrt.windows.ui.notifications import (  # pyright: ignore[reportMissingModuleSource]
    ToastNotification,
    ToastNotificationManager,
)

if TYPE_CHECKING:
    from pathlib import Path


def toast_xml(title: str, message: str, icon_path: Path | None) -> str:
    """Describe a short, silent toast in Windows' notification format."""
    toast = ET.Element('toast', duration='short')
    binding = ET.SubElement(ET.SubElement(toast, 'visual'), 'binding', template='ToastGeneric')
    ET.SubElement(binding, 'text').text = title
    ET.SubElement(binding, 'text').text = message
    if icon_path is not None:
        ET.SubElement(
            binding,
            'image',
            {'placement': 'appLogoOverride', 'hint-crop': 'circle', 'src': str(icon_path)},
        )
    ET.SubElement(toast, 'audio', silent='true')
    return ET.tostring(toast, encoding='unicode')


def show_toast(app_id: str, title: str, message: str, icon_path: Path | None = None) -> None:
    """Show a toast on behalf of a registered application.

    Parameters
    ----------
    app_id
        The AppUserModelID the toast belongs to, which decides its name in Windows.
    title, message
        The two lines of text.
    icon_path
        Picture shown beside the text.

    Raises
    ------
    OSError
        If Windows refuses the notification.
    """
    document = XmlDocument()
    document.load_xml(toast_xml(title, message, icon_path))
    notifier = ToastNotificationManager.create_toast_notifier_with_id(app_id)
    notifier.show(ToastNotification(document))
