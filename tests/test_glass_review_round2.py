"""Regression tests for PR 86's disabled tabs and scoped conflicts."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from fleasion.config import manager
from fleasion.gui import glass, replacer_config
from fleasion.gui.conflicts import find_conflicts
from fleasion.localization import tr
from fleasion.utils.formats.json_types import JsonValue


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> manager.ConfigManager:
    monkeypatch.setattr(manager, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(manager, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(manager, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return manager.ConfigManager()


@pytest.fixture
def app() -> QApplication:
    existing = QApplication.instance()
    return existing if isinstance(existing, QApplication) else QApplication([])


def _enable(config: manager.ConfigManager, name: str, rules: list[dict[str, object]]) -> None:
    assert config.create_config(name)
    config.set_replacement_rules(name, cast('list[JsonValue]', rules))
    config.set_config_enabled(name, True)


def test_palette_excludes_disabled_tabs_and_rechecks_stale_navigation(
    app: QApplication, config: manager.ConfigManager
) -> None:
    window = replacer_config.ReplacerConfigWindow(config)
    try:
        tabs = window.tab_widget
        assert tabs.count() >= 2
        tabs.setTabEnabled(0, True)
        tabs.setTabEnabled(1, True)
        tabs.setCurrentIndex(0)
        nav_kind = tr('ui.gui.command_palette.kind_go_to')
        title = tabs.tabText(1)
        commands = window._palette_commands()  # pyright: ignore[reportPrivateUsage]
        command = next(c for c in commands if c.kind == nav_kind and c.title == title)

        # The palette was opened while this tab was ready, but preload later locked it
        tabs.setTabEnabled(1, False)
        command.run()
        assert tabs.currentIndex() == 0
        assert all(
            c.title != title
            for c in window._palette_commands()  # pyright: ignore[reportPrivateUsage]
            if c.kind == nav_kind
        )
        tabs.setTabEnabled(1, True)
        command.run()
        assert tabs.currentIndex() == 1
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_asset_type_and_exact_id_are_reported_as_potential_overlap(
    config: manager.ConfigManager
) -> None:
    _enable(config, 'type', [{'replace_ids': ['Mesh'], 'with_id': 2010}])
    _enable(config, 'asset', [{'replace_ids': [1001], 'with_id': 2020}])
    (conflict,) = find_conflicts(config)
    assert conflict.potential
    assert '1001' in conflict.asset and 'Mesh' in conflict.asset
    assert {claim.config for claim in conflict.claims} == {'type', 'asset'}
    assert conflict.asset != '1001'


def test_potential_overlap_requires_different_configs(config: manager.ConfigManager) -> None:
    _enable(
        config, 'one',
        [
            {'replace_ids': ['Mesh'], 'with_id': 2010},
            {'replace_ids': [1001], 'with_id': 2020},
        ],
    )
    assert find_conflicts(config) == []


def test_texpack_slot_scope_overlap(config: manager.ConfigManager) -> None:
    _enable(config, 'wildcard', [{'replace_ids': ['TexturePack:1'], 'with_id': 2010}])
    _enable(config, 'exact', [{'replace_ids': ['1001:1'], 'with_id': 2020}])
    (conflict,) = find_conflicts(config)
    assert conflict.potential
    assert 'TexturePack:1' in conflict.asset
    assert {claim.config for claim in conflict.claims} == {'wildcard', 'exact'}


@pytest.mark.parametrize(
    ('first', 'second', 'expected'),
    [
        ('TexturePack:1', 1001, True),
        ('TexturePack:1', 'TexturePack', True),
        ('R6Animation', 1001, False),
        ('R15Animation', 'Animation', False),
        ('R6Animation', 'R15Animation', False),
        (1001, '1001:1', True),
        ('TexturePack', '1001:1', True),
        ('TexturePack:1', '1001:1', True),
        ('Mesh', 1001, True),
        ('TexturePack:1', 'Mesh', False),
        ('R6Animation', 'TexturePack', False),
        ('R6Animation', 'Mesh', False),
        ('TexturePack:1', 'TexturePack:2', False),
        ('1001:1', '1001:2', False),
        ('1001:1', '1002:1', False),
        (1001, 1002, False),
        ('Mesh', 'Audio', False),
    ],
)
def test_conflict_overlap_follows_possible_proxy_request(
    config: manager.ConfigManager, first: str | int, second: str | int, expected: bool
) -> None:
    _enable(config, 'a', [{'replace_ids': [first], 'with_id': 2001}])
    _enable(config, 'b', [{'replace_ids': [second], 'with_id': 2002}])
    overlaps = find_conflicts(config)
    assert bool(overlaps) is expected
    if expected:
        assert len(overlaps) == 1
        assert overlaps[0].potential
        assert {claim.config for claim in overlaps[0].claims} == {'a', 'b'}


def test_animated_proxy_type_ids_use_shared_matching_constraints() -> None:
    from fleasion.proxy.addons.texture_stripper import entries
    from fleasion.utils.roblox.asset_types import ANIMATION_TYPES

    assert all(entries.is_animation({'assetTypeId': type_id}) for type_id in ANIMATION_TYPES)
    assert not entries.is_animation({'assetTypeId': 1})


def test_dashboard_tab_switches_keep_one_complete_frame_transition(
    app: QApplication, config: manager.ConfigManager
) -> None:
    from PySide6.QtCore import QEvent, QPropertyAnimation
    from PySide6.QtTest import QTest

    from fleasion.gui.command_palette import _TabFade  # pyright: ignore[reportPrivateUsage]

    window = replacer_config.ReplacerConfigWindow(config)
    try:
        tabs = window.tab_widget
        window.show()
        app.processEvents()
        for index in range(tabs.count()):
            tabs.setTabEnabled(index, True)

        for attempt in range(100):
            current = attempt % tabs.count()
            tabs.setCurrentIndex(current)
            app.processEvents()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            for index in range(tabs.count()):
                page = tabs.widget(index)
                assert page is not None
                assert page.graphicsEffect() is None
            frames = tabs.findChildren(_TabFade)
            assert len(frames) <= 1
            if glass.theme.active:
                assert not frames
                assert tabs.currentWidget().isVisible()
            elif attempt > 0:
                assert len(frames) == 1
                assert not frames[0]._frame.isNull()  # pyright: ignore[reportPrivateUsage]
            assert len(tabs.findChildren(QPropertyAnimation)) <= 1

        QTest.qWait(250)
        for index in range(tabs.count()):
            page = tabs.widget(index)
            assert page is not None
            assert page.graphicsEffect() is None
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not tabs.findChildren(_TabFade)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_many_unrelated_asset_ids_do_not_create_spurious_conflicts(
    config: manager.ConfigManager,
) -> None:
    _enable(config, 'even', [{'replace_ids': list(range(1000, 5000, 2)), 'with_id': 8001}])
    _enable(config, 'odd', [{'replace_ids': list(range(1001, 5000, 2)), 'with_id': 8002}])
    assert find_conflicts(config) == []
