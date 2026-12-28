"""Replacement targets are checked once each, and one failure never blocks the others."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.addons.texture_stripper.precheck import ReplacementPrecheck

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.addons.texture_stripper.scraper import CacheScraperLike
    from fleasion.proxy.assets.texpack_slots import AssetKey


class _Scraper:
    """Answers asset requests by ID: a body for public assets, 403 for private ones."""

    def __init__(self, public: set[int], private: set[int] | None = None) -> None:
        self.public = public
        self.private = private or set()
        self.checked: list[int] = []
        self.on_check: Callable[[int], None] = lambda _target: None
        self.cookie_error: Exception | None = None

    def get_roblosecurity(self, *, wait: bool = False) -> str | None:
        del wait
        if self.cookie_error is not None:
            raise self.cookie_error
        return None

    def https_get(
        self, hostname: str, path: str, **_kwargs: object
    ) -> tuple[bytes | None, int | None] | None:
        if hostname != 'assetdelivery.roblox.com':
            return None
        target = int(path.rpartition('=')[2])
        self.checked.append(target)
        self.on_check(target)
        if target in self.public:
            return b'data', 200
        return None, 403 if target in self.private else 404

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, **_kwargs: object
    ) -> tuple[bytes, int]:
        return f'private {asset_id}'.encode(), 200


def _precheck(scraper: _Scraper, targets: dict[AssetKey, int], folder: Path) -> ReplacementPrecheck:
    maps: ReplacementMaps = (targets, set(), {}, {})
    precheck = ReplacementPrecheck(lambda: maps, lambda: cast('CacheScraperLike', scraper))
    precheck.predownload_dir = folder
    return precheck


#
# Failures
#


def test_an_error_before_the_checks_releases_every_target(tmp_path: Path) -> None:
    scraper = _Scraper({10, 20})
    scraper.cookie_error = RuntimeError('browser database is locked')
    precheck = _precheck(scraper, {'1:0': 10, '2:0': 20}, tmp_path)

    precheck.run()

    assert precheck.in_progress == set()
    assert set(precheck.retry_after) == {10, 20}

    # They are checked once the pause is over
    scraper.cookie_error = None
    precheck.retry_after.clear()
    assert precheck.needs_check([10, 20])
    precheck.run()
    assert precheck.checked_public == {10, 20}


def test_an_error_in_one_check_leaves_the_others_unharmed(tmp_path: Path) -> None:
    def fail(target: int) -> None:
        if target == 10:
            msg = 'unexpected response'
            raise ValueError(msg)

    scraper = _Scraper({10, 20})
    scraper.on_check = fail
    precheck = _precheck(scraper, {'1:0': 10, '2:0': 20}, tmp_path)

    precheck.run()

    assert precheck.in_progress == set()
    assert precheck.checked_public == {20}
    assert set(precheck.retry_after) == {10}


def test_a_download_that_breaks_off_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    precheck = _precheck(_Scraper(set(), {10}), {'1:0': 10}, tmp_path)

    def write_half(path: Path, data: bytes) -> int:
        with path.open('wb') as output:
            output.write(data[:3])
        msg = 'disk full'
        raise OSError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(type(tmp_path), 'write_bytes', write_half)
        precheck.run()
        assert precheck.local_copy(10) is None
    assert list(tmp_path.iterdir()) == []

    path = precheck.local_copy(10)
    assert path is not None
    assert (tmp_path / '10.dat').read_bytes() == b'private 10'


#
# Repeat checks
#


def test_a_new_target_is_checked_alone(tmp_path: Path) -> None:
    scraper = _Scraper({10, 30}, {20})
    targets: dict[AssetKey, int] = {'1:0': 10, '2:0': 20}
    precheck = _precheck(scraper, targets, tmp_path)
    precheck.run()
    assert scraper.checked == [10, 20]

    targets['3:0'] = 30
    precheck.run()

    assert scraper.checked == [10, 20, 30]


def test_a_local_copy_deleted_since_is_made_again(tmp_path: Path) -> None:
    scraper = _Scraper(set(), {20})
    precheck = _precheck(scraper, {'2:0': 20}, tmp_path)
    precheck.run()
    assert not precheck.needs_check([20])

    (tmp_path / '20.dat').unlink()

    assert precheck.needs_check([20])
    precheck.run()
    assert (tmp_path / '20.dat').read_bytes() == b'private 20'
    assert not precheck.needs_check([20])


def test_listing_animations_copes_with_targets_found_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    precheck = _precheck(_Scraper(set()), {}, tmp_path)
    precheck.predownloaded[1] = str(tmp_path / '1.rbxm')

    def look_up(_asset_id: int) -> bool:
        precheck.predownloaded[len(precheck.predownloaded) + 1] = str(tmp_path / 'later.rbxm')
        return True

    monkeypatch.setattr(precheck, 'is_animation_asset', look_up)
    precheck.predownloaded[2] = str(tmp_path / '2.dat')

    assert precheck.animation_paths()[:2] == [str(tmp_path / '1.rbxm'), str(tmp_path / '2.dat')]
