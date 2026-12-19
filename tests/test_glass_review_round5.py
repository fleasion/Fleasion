"""Glass title bar and conflict footer regressions."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from fleasion.config import app_config as app_config_module
from fleasion.gui.conflicts import ConflictBadge
from fleasion.gui.glass import chrome
from fleasion.localization import tr

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def app() -> Iterator[QApplication]:
    existing = QApplication.instance()
    application = existing if isinstance(existing, QApplication) else QApplication([])
    yield application
    application.processEvents()


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> app_config_module.AppConfig:
    monkeypatch.setattr(app_config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(app_config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return app_config_module.load_app_config()


def test_glass_titlebar_maximizes_only_on_left_doubleclick(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = QWidget()
    titlebar = chrome.GlassTitleBar(window)
    actions: list[str] = []

    def record_maximize(action: chrome.WindowButton) -> None:
        actions.append(action)

    monkeypatch.setattr(titlebar, '_press', record_maximize)
    try:
        for button in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton, Qt.MouseButton.LeftButton):
            QTest.mouseDClick(titlebar, button)
        assert actions == ['max']
    finally:
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize(
    ('rules', 'expected_key', 'counts'),
    [
        ([('a', 1001), ('b', 1001)], 'badge_count', (1, 0)),
        ([('a', 'Mesh'), ('b', 1001)], 'badge_potential', (0, 1)),
        ([('a', 1001), ('b', 1001), ('c', 'Mesh')], 'badge_mixed', (1, 1)),
    ],
)
def test_conflict_footer_reports_exact_and_potential_separately(
    app: QApplication,
    config: app_config_module.AppConfig,
    rules: list[tuple[str, str | int]],
    expected_key: str,
    counts: tuple[int, int],
) -> None:
    for name, asset in rules:
        assert config.profiles.create(name)
        config.profiles.set_rules(name, [{'replace_ids': [asset], 'with_id': 2010}])
        config.profiles.set_enabled(name, True)
    badge = ConflictBadge(config.profiles)
    try:
        assert sum(not c.potential for c in badge.conflicts) == counts[0]
        assert sum(c.potential for c in badge.conflicts) == counts[1]
        assert badge.text() == tr(f'ui.gui.conflicts.{expected_key}', value0=counts[0] or counts[1], value1=counts[1])
    finally:
        badge.deleteLater()
        app.processEvents()
