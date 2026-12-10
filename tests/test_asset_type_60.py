"""Undocumented Roblox localization asset types remain consistently named."""

from __future__ import annotations

from fleasion.cache.cache_manager import CacheManager
from fleasion.config.manager import ASSET_TYPE_NAMES
from fleasion.utils.roblox.asset_types import ASSET_TYPES


def test_localization_translation_type_60_is_recognized_by_all_consumers() -> None:
    assert CacheManager.ASSET_TYPES[60] == 'LocalizationTableTranslation'
    assert ASSET_TYPES[60] == 'LocalizationTableTranslation'
    assert ASSET_TYPE_NAMES[60] == 'localizationtabletranslation'
