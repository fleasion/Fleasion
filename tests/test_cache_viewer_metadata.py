from collections.abc import Callable, Mapping
from typing import cast

from fleasion.cache import cache_viewer as cache_viewer_module
from fleasion.cache.cache_viewer import COL_TOGGLE_WIDTH


def _metadata_needs_resolution(info: Mapping[str, object]) -> bool:
    callback = cast(
        'Callable[[Mapping[str, object]], bool]',
        cache_viewer_module.__dict__['_asset_metadata_needs_resolution'],
    )
    return callback(info)


def _copy_converted_varnames() -> tuple[str, ...]:
    method = getattr(cache_viewer_module.CacheViewerTab, '_copy_converted')
    return cast('tuple[str, ...]', method.__code__.co_varnames)


def test_cache_viewer_toggle_column_width_constant_is_defined() -> None:
    assert COL_TOGGLE_WIDTH == 14


def test_numeric_creator_remains_pending_after_asset_metadata_resolves() -> None:
    info = {
        'resolved_name': 'reload3',
        'creator_id': 53537032,
        'creator_name': None,
        'created_at': '2015-11-26T14:44:33Z',
        'updated_at': '2025-11-26T14:44:33Z',
    }

    assert _metadata_needs_resolution(info)


def test_named_creator_completes_asset_metadata_resolution() -> None:
    info = {
        'resolved_name': 'reload3',
        'creator_id': 53537032,
        'creator_name': 'Aesthetical',
        'created_at': '2015-11-26T14:44:33Z',
        'updated_at': '2025-11-26T14:44:33Z',
    }

    assert not _metadata_needs_resolution(info)


def test_asset_without_creator_can_still_complete_resolution() -> None:
    info = {
        'resolved_name': 'creatorless',
        'creator_id': None,
        'creator_name': None,
        'created_at': '',
        'updated_at': '',
    }

    assert not _metadata_needs_resolution(info)


def test_copy_converted_keeps_gzip_binding_global() -> None:
    assert 'gzip_module' not in _copy_converted_varnames()


def test_cache_viewer_has_qapplication_for_screen_fallback() -> None:
    from fleasion.cache import cache_viewer

    assert cache_viewer.QApplication is not None


class _CountingStop:
    """Stop event that ends the resolver loop after a fixed number of waits."""

    def __init__(self, waits: int) -> None:
        self.remaining = waits

    def is_set(self) -> bool:
        return self.remaining <= 0

    def wait(self, _timeout: float) -> bool:
        self.remaining -= 1
        return self.is_set()


class _Signal:
    def emit(self) -> None:
        pass


class _CacheManager:
    def save_index(self) -> None:
        pass


class _ResolverTab:
    """The attributes ``_name_resolver_loop`` reads, with fake Roblox APIs."""

    def __init__(self) -> None:
        self._name_resolver_stop = _CountingStop(20)
        self._name_retry_after: dict[str, float] = {}
        self._show_names = True
        self._resolver_row_count = 0
        self._asset_info: dict[str, dict[str, object]] = {'4603655906': {'row': 0}}
        self._sync_table_requested = _Signal()
        self.cache_manager = _CacheManager()
        self.asset_fetches = 0

    def _get_roblosecurity(self) -> str:
        return 'cookie'

    def _fetch_asset_names(
        self, asset_ids: list[str], _cookie: str | None
    ) -> dict[str, dict[str, object]]:
        self.asset_fetches += 1
        return {
            asset_id: {
                'name': 'SolidModel',
                'creator_id': 11422946315,
                'creator_type': 1,
                'created_at': '2020-01-16T17:54:39.76Z',
                'updated_at': '2020-01-16T17:54:39.76Z',
            }
            for asset_id in asset_ids
        }

    def _fetch_creator_names(self, _creators: dict[int, int], _sess: object) -> dict[int, str]:
        # Roblox answers deleted users with an empty list
        return {}

    def _save_resolved_name_to_index(self, _asset_id: str, _name: object) -> None:
        pass

    def _save_resolved_creator_to_index(self, *_args: object) -> None:
        pass

    def _save_resolved_timestamps_to_index(self, *_args: object) -> None:
        pass

    def _defer_unresolved_names(self, batch: list[str]) -> None:
        defer = cast(
            'Callable[[object, list[str]], None]',
            vars(cache_viewer_module.CacheViewerTab)['_defer_unresolved_names'],
        )
        defer(self, batch)


def test_unresolvable_creator_is_not_refetched_every_pass() -> None:
    tab = _ResolverTab()
    loop = cast(
        'Callable[[object], None]',
        vars(cache_viewer_module.CacheViewerTab)['_name_resolver_loop'],
    )

    loop(tab)

    state = vars(tab)
    assert tab.asset_fetches == 1
    assert _metadata_needs_resolution(state['_asset_info']['4603655906'])
    assert '4603655906' in state['_name_retry_after']
