"""Quick start instructions that name the dashboard's real, translated controls."""

from __future__ import annotations

from html import escape
from typing import Final, override

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QLabel

from fleasion.localization import tr, verbatim

from .page import SetupPage, card, paragraph

BADGE_SIZE: Final = 28
"""Diameter of the numbered circle beside each step."""

STEP_SPACING: Final = 24
"""Gap between steps, and between a badge and its text."""


def _badge(number: int) -> QLabel:
    """A filled accent circle showing a step number."""
    badge = QLabel(str(number))
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setFixedSize(BADGE_SIZE, BADGE_SIZE)
    badge.setStyleSheet(
        'background: palette(highlight); color: palette(highlighted-text);'
        f'border-radius: {BADGE_SIZE // 2}px; font-weight: bold;'
    )
    return badge


def _control(text: str) -> str:
    """A control's label, bold so it stands out inside a sentence."""
    return f'<b>{escape(text)}</b>'


class GuidePage(SetupPage):
    def __init__(self) -> None:
        super().__init__()
        self.find_asset = paragraph()
        self.replace_asset = paragraph()
        self.clear_cache = paragraph()

        steps = QGridLayout()
        steps.setSpacing(STEP_SPACING)
        steps.setColumnStretch(1, 1)
        for row, step in enumerate((self.find_asset, self.replace_asset, self.clear_cache)):
            steps.addWidget(_badge(row + 1), row, 0)
            steps.addWidget(step, row, 1)
        self.body.addWidget(card(steps))

    @override
    def translate(self) -> None:
        self.set_heading(tr('onboarding.guide.title'), tr('onboarding.guide.intro'))

        self.find_asset.setText(
            tr(
                'onboarding.guide.find',
                replacer=_control(tr('ui.gui.replacer_config.replacer')),
                games=_control(tr('ui.gui.replacer_config.scraped_games')),
            )
        )
        self.replace_asset.setText(
            tr(
                'onboarding.guide.replace',
                add=_control(tr('replacer.rules.add_new')),
                default=_control(verbatim('Default')),
            )
        )
        self.clear_cache.setText(
            tr('onboarding.guide.clear', cache=_control(tr('ui.gui.delete_cache.clear_cache')))
        )
