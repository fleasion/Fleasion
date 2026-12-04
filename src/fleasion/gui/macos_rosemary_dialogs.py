"""Small in-app confirmation dialogs for consented macOS Rosemary operations."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout, QWidget

from fleasion.localization import tr


class RosemaryChoiceDialog(QDialog):
    """A themed modal question with an explicit, non-default affirmative choice."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        title: str,
        question: str,
        accept_label: str | None = None,
        decline_label: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName('FleasionRosemaryDecision')
        self.setWindowTitle(title)
        self.setModal(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)
        message = QLabel(question, self)
        message.setObjectName('FleasionRosemaryQuestion')
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setWordWrap(True)
        layout.addWidget(message)

        if accept_label is None or decline_label is None:
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.No,
                parent=self,
            )
            decline = buttons.button(QDialogButtonBox.StandardButton.No)
        else:
            buttons = QDialogButtonBox(parent=self)
            buttons.addButton(accept_label, QDialogButtonBox.ButtonRole.AcceptRole)
            decline = buttons.addButton(decline_label, QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        decline.setDefault(True)
        layout.addWidget(buttons)
        self.setMinimumWidth(340)
        self.setMaximumWidth(520)


class RosemaryDownloadConsentDialog(RosemaryChoiceDialog):
    """Ask for consent to download the trusted runtime before launching Roblox."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent,
            title=tr('macos_rosemary.consent_title'),
            question=tr('macos_rosemary.consent_message'),
        )


class RosemaryUpdateConsentDialog(RosemaryChoiceDialog):
    """Offer a signed Rosemary update without automatically installing it."""

    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(
            parent,
            title=tr('macos_rosemary.update_title'),
            question=tr('macos_rosemary.update_message'),
            accept_label=tr('macos_rosemary.update_now'),
            decline_label=tr('macos_rosemary.update_later'),
        )


class RosemaryCloseNativeDialog(RosemaryChoiceDialog):
    """Warn before closing a running native Roblox session."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent,
            title=tr('macos_rosemary.close_native_title'),
            question=tr('macos_rosemary.close_native_message'),
        )
