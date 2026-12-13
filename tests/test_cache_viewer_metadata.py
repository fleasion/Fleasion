"""Check the cache viewer's metadata resolution: when an asset counts as resolved, and the resolver's back-off."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from fleasion.cache.viewer import names as names_module
from fleasion.cache.viewer.columns import COL_TOGGLE_WIDTH
from fleasion.cache.viewer.names import NameResolver
from fleasion.cache.viewer.records import needs_resolution
from fleasion.utils.roblox import web

if TYPE_CHECKING:
    import pytest

    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.viewer.records import ResolvedAssetInfo


def test_cache_viewer_toggle_column_width_constant_is_defined() -> None:
    assert COL_TOGGLE_WIDTH == 14


def test_numeric_creator_remains_pending_after_asset_metadata_resolves() -> None:
    info: ResolvedAssetInfo = {
        'resolved_name': 'reload3',
        'creator_id': 53537032,
        'creator_name': None,
        'created_at': '2015-11-26T14:44:33Z',
        'updated_at': '2025-11-26T14:44:33Z',
    }
    assert needs_resolution(info)


def test_named_creator_completes_asset_metadata_resolution() -> None:
    info: ResolvedAssetInfo = {
        'resolved_name': 'reload3',
        'creator_id': 53537032,
        'creator_name': 'Aesthetical',
        'created_at': '2015-11-26T14:44:33Z',
        'updated_at': '2025-11-26T14:44:33Z',
    }
    assert not needs_resolution(info)


def test_asset_without_creator_can_still_complete_resolution() -> None:
    info: ResolvedAssetInfo = {
        'resolved_name': 'creatorless',
        'creator_id': None,
        'creator_name': None,
        'created_at': '',
        'updated_at': '',
    }
    assert not needs_resolution(info)


class _CacheManager:
    index: dict[str, dict[str, object]] = {'assets': {}}

    def save_index(self) -> None:
        pass


class _CountingStop:
    """Stop event that ends the resolver loop after a fixed number of waits."""

    def __init__(self, waits: int) -> None:
        self.remaining = waits

    def is_set(self) -> bool:
        return self.remaining <= 0

    def wait(self, _timeout: float) -> bool:
        self.remaining -= 1
        return self.is_set()

    def set(self) -> None:
        self.remaining = 0


def test_unresolvable_creator_is_not_refetched_every_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetches: list[list[str]] = []

    def fetch_metadata(_sess: object, asset_ids: list[str]) -> dict[str, web.AssetMetadata]:
        fetches.append(list(asset_ids))
        return {
            asset_id: web.AssetMetadata(
                name='SolidModel',
                type=39,
                creator_id=11422946315,
                creator_type=1,
                created_at='2020-01-16T17:54:39.76Z',
                updated_at='2020-01-16T17:54:39.76Z',
            )
            for asset_id in asset_ids
        }

    def no_creator_names(_sess: object, _creators: object, **_kwargs: object) -> dict[int, str]:
        # Roblox answers deleted users with an empty list
        return {}

    monkeypatch.setattr(names_module.web, 'fetch_asset_metadata', fetch_metadata)
    monkeypatch.setattr(names_module.web, 'fetch_creator_names', no_creator_names)
    monkeypatch.setattr(names_module, 'get_roblosecurity', lambda: 'cookie')
    manager = cast('CacheManager', _CacheManager())
    resolver = NameResolver(manager, enabled=lambda: True)
    resolver.asset_info['4603655906'] = {'row': 0}
    state = vars(resolver)
    state['_stop'] = _CountingStop(20)

    resolver._run()  # pyright: ignore[reportPrivateUsage]

    assert fetches == [['4603655906']]
    assert needs_resolution(resolver.asset_info['4603655906'])
    assert '4603655906' in state['_retry_after']
