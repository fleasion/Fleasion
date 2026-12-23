"""Navigation and confirmed choices for the first-run setup dialog."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout

from fleasion.gui import glass
from fleasion.localization import (
    apply_language_direction,
    get_language,
    is_right_to_left,
    set_language,
    tr,
)
from fleasion.metadata import APP_METADATA

from .guide import GuidePage
from .language import LanguagePage
from .page import CONTROL_HEIGHT, page_font
from .preferences import PreferencesPage
from .safety import SafetyPage

if TYPE_CHECKING:
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from fleasion.config.app_config import AppConfig

    from .page import SetupPage
    from .preferences import StartupOptions


#
# Layout
#

CONTENT_MARGINS: Final = (30, 24, 30, 24)
"""Padding between the window edge and the pages: left, top, right, bottom."""

CONTENT_SPACING: Final = 20
"""Gap between the page, its footer and the navigation bar."""

BACK_WIDTH: Final = 108
"""Minimum width of the Back button."""

NEXT_WIDTH: Final = 150
"""Minimum width of the Next button, which also holds the longer finishing label."""


#
# Opening size
#

MIN_WIDTH: Final = 744
"""Narrowest width the dialog opens at."""

MIN_HEIGHT: Final = 546
"""Shortest height the dialog opens at."""

HEIGHT_IN_LINES: Final = 26
"""Opening height in lines of body text, so larger fonts get a taller dialog."""

MAX_SCREEN_WIDTH: Final = 0.9
"""Largest share of the available screen width the dialog opens at."""

MAX_SCREEN_HEIGHT: Final = 0.85
"""Largest share of the available screen height the dialog opens at."""


class FirstTimeSetupDialog(QDialog):
    """Walk a new user through language, a quick guide, safety and startup choices.

    The dialog saves nothing itself; ``prompt_first_time_setup`` commits the
    choices once the user finishes.
    """

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        glass.theme.prepare(self)
        self.setWindowTitle(APP_METADATA.name)

        # Pages, in the order the user sees them
        self.languages = LanguagePage(config.settings.language)
        self.guide = GuidePage()
        self.safety = SafetyPage()
        self.preferences = PreferencesPage(config.settings)
        self.steps: tuple[SetupPage, ...] = (
            self.languages,
            self.guide,
            self.safety,
            self.preferences,
        )

        self.pages = QStackedWidget()
        for page in self.steps:
            self.pages.addWidget(page)
            page.complete_changed.connect(self._update_navigation)

        self._build_layout()
        glass.theme.attach(self)
        self._fit_to_screen()

        # Choosing a language previews it; each later page translates as it appears
        self.languages.choices.idClicked.connect(self._preview)
        self.pages.currentChanged.connect(self._show_step)
        self._preview()
        if selected := self.languages.choices.checkedButton():
            selected.setFocus()

    @property
    def current_page(self) -> SetupPage:
        return self.steps[self.pages.currentIndex()]

    #
    # Layout
    #

    def _build_layout(self) -> None:
        content = QVBoxLayout()
        content.setContentsMargins(*CONTENT_MARGINS)
        content.setSpacing(CONTENT_SPACING)
        content.addWidget(self.pages, 1)
        for page in self.steps:
            if page.footer is not None:
                content.addWidget(page.footer)
        content.addLayout(self._navigation_bar())

        # Glass inserts its title bar above the padded content
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(content)

    def _navigation_bar(self) -> QHBoxLayout:
        self.back = QPushButton()
        self.back.setAutoDefault(False)
        self.back.setMinimumSize(BACK_WIDTH, CONTROL_HEIGHT)
        self.back.setFont(page_font())
        self.back.clicked.connect(self._back)

        self.next_button = QPushButton()
        self.next_button.setDefault(True)
        self.next_button.setMinimumSize(NEXT_WIDTH, CONTROL_HEIGHT)
        self.next_button.setFont(page_font(bold=True))
        self.next_button.clicked.connect(self._next)

        self.progress = QLabel()
        self.progress.setFont(page_font())

        bar = QHBoxLayout()
        bar.addWidget(self.back)
        bar.addStretch()
        bar.addWidget(self.progress)
        bar.addStretch()
        bar.addWidget(self.next_button)
        return bar

    def _fit_to_screen(self) -> None:
        left, _top, right, _bottom = CONTENT_MARGINS
        width = max(MIN_WIDTH, self.languages.preferred_width + left + right)
        height = max(MIN_HEIGHT, self.languages.fontMetrics().height() * HEIGHT_IN_LINES)

        available = self.screen().availableGeometry()
        self.resize(
            min(width, int(available.width() * MAX_SCREEN_WIDTH)),
            min(height, int(available.height() * MAX_SCREEN_HEIGHT)),
        )

    #
    # Navigation
    #

    def _preview(self) -> None:
        language = self.languages.selected_language()
        if language != get_language():
            set_language(language)
            self.safety.withdraw_acknowledgment()

        right_to_left = is_right_to_left()
        self.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if right_to_left else Qt.LayoutDirection.LeftToRight
        )
        self.languages.translate()
        self._update_navigation()

    def _show_step(self, index: int) -> None:
        page = self.steps[index]
        page.translate()
        page.verticalScrollBar().setValue(0)
        self._update_navigation()

    def _update_navigation(self) -> None:
        page = self.current_page
        index = self.pages.currentIndex()
        first = index == 0
        last = index == len(self.steps) - 1

        self.progress.setText(tr('onboarding.step', step=index + 1, total=len(self.steps)))
        self.back.setText(tr('app.exit_fleasion') if first else tr('onboarding.back'))
        self.next_button.setText(tr('onboarding.finish') if last else tr('onboarding.next'))
        self.next_button.setEnabled(page.is_complete())

        # Only the current page's footer is shown
        for step in self.steps:
            if step.footer is not None:
                step.footer.setVisible(step is page)

    def _back(self) -> None:
        index = self.pages.currentIndex()
        if index == 0:
            self.reject()
        else:
            self.pages.setCurrentIndex(index - 1)

    def _next(self) -> None:
        if not self.current_page.is_complete():
            return

        index = self.pages.currentIndex()
        if index == len(self.steps) - 1:
            self.accept()
        else:
            self.pages.setCurrentIndex(index + 1)

    @override
    def keyPressEvent(self, event: QKeyEvent, /) -> None:
        # Escape steps back instead of throwing away the choices made so far
        if event.key() == Qt.Key.Key_Escape and self.pages.currentIndex() > 0:
            self._back()
            return
        super().keyPressEvent(event)


def prompt_first_time_setup(app: QApplication, config: AppConfig) -> StartupOptions | None:
    """Run the setup dialog, saving its language and client only if the user finishes.

    Returns
    -------
    StartupOptions or None
        The integrations to create once the tray is ready, or None when the user exits.
    """
    dialog = FirstTimeSetupDialog(config)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            # Drop the previewed language
            set_language(config.settings.language)
            return None

        config.settings.language = get_language()
        apply_language_direction(app)
        if (client := dialog.preferences.linux_client()) is not None:
            config.settings.linux_client = client
        return dialog.preferences.options()
    finally:
        dialog.deleteLater()
