"""Undocumented Roblox localization asset types remain consistently named."""

from __future__ import annotations

from fleasion.cache.cache_manager import CacheManager
from fleasion.utils.roblox.asset_types import AssetType


def test_localization_translation_type_60_is_recognized_by_all_consumers() -> None:
    assert AssetType(60) is AssetType.LocalizationTableTranslation
    assert AssetType.from_name('localizationtabletranslation') is AssetType.LocalizationTableTranslation
    assert CacheManager().get_asset_type_name(60) == 'LocalizationTableTranslation'


def test_unknown_type_ids_are_kept_as_numbers() -> None:
    assert AssetType.of(999) is None
    assert 999 not in AssetType
    assert CacheManager().get_asset_type_name(999) == 'Unknown(999)'
    assert f'{AssetType.Mesh}_123' == '4_123'
