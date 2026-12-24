"""Undocumented Roblox localization asset types remain consistently named."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from fleasion.cache import cache_manager
from fleasion.cache.cache_manager import CacheManager
from fleasion.utils.roblox.asset_types import AssetType

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _own_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_manager, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_manager, 'EXPORTS_DIR', tmp_path / 'Exports')


def test_localization_translation_type_60_is_recognized_by_all_consumers() -> None:
    assert AssetType(60) is AssetType.LocalizationTableTranslation
    assert AssetType.from_name('localizationtabletranslation') is AssetType.LocalizationTableTranslation
    assert CacheManager().get_asset_type_name(60) == 'LocalizationTableTranslation'


def test_unknown_type_ids_are_kept_as_numbers() -> None:
    assert AssetType.of(999) is None
    assert 999 not in AssetType
    assert CacheManager().get_asset_type_name(999) == 'Unknown(999)'
    assert f'{AssetType.Mesh}_123' == '4_123'
