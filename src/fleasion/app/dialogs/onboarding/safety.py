"""Disclose memory access and account risks before setup can continue."""

from __future__ import annotations

from typing import Final, override

from PySide6.QtWidgets import QCheckBox, QVBoxLayout

from fleasion.localization import tr

from .page import CONTROL_HEIGHT, SetupPage, card, page_font, paragraph

PARAGRAPH_SPACING: Final = 6
"""Gap between a disclosure heading and its text."""

TOPIC_SPACING: Final = 10
"""Extra gap between the two disclosures inside the card."""


class SafetyPage(SetupPage):
    def __init__(self) -> None:
        super().__init__()

        # Memory access and account risk share one card
        self.memory_title = paragraph(bold=True)
        self.memory = paragraph()
        self.account_title = paragraph(bold=True)
        self.account = paragraph()

        details = QVBoxLayout()
        details.setSpacing(PARAGRAPH_SPACING)
        details.addWidget(self.memory_title)
        details.addWidget(self.memory)
        details.addSpacing(TOPIC_SPACING)
        details.addWidget(self.account_title)
        details.addWidget(self.account)
        self.body.addWidget(card(details))

        self.liability = paragraph()
        self.body.addWidget(self.liability)

        # The dialog keeps the acknowledgment in view below the scrolling text
        self.acknowledgment = QCheckBox()
        self.acknowledgment.setMinimumHeight(CONTROL_HEIGHT)
        self.acknowledgment.setFont(page_font(bold=True))
        self.acknowledgment.toggled.connect(self.complete_changed)
        self.footer = self.acknowledgment

    def withdraw_acknowledgment(self) -> None:
        """Ask again, since the user hasn't read the text in its new language."""
        self.acknowledgment.setChecked(False)

    @override
    def is_complete(self) -> bool:
        return self.acknowledgment.isChecked()

    @override
    def translate(self) -> None:
        self.set_heading(tr('onboarding.safety.title'))
        self.memory_title.setText(tr('onboarding.safety.memory_title'))
        self.memory.setText(tr('onboarding.safety.memory'))
        self.account_title.setText(tr('onboarding.safety.account_title'))
        self.account.setText(tr('onboarding.safety.account'))
        self.liability.setText(tr('onboarding.safety.liability'))
        self.acknowledgment.setText(tr('onboarding.safety.acknowledge'))
