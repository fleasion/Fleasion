"""Check replacement targets ahead of use and keep local copies of private ones.

An ID-to-ID replacement only works when Roblox can download the target. A
private target is downloaded once through a place that can access it, then
served as a local file so the batch request needs no change.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Final

lazy from libfleasion.asset import classify

from fleasion.cache.atomic_files import replacing
from fleasion.proxy.assets.texpack_slots import normalize_asset_id
from fleasion.utils import APP_CACHE_DIR, format_count, log_buffer
from fleasion.utils.animation.rig import VIRTUAL_ANIMATION_RIGS
from fleasion.utils.roblox.asset_types import ANIMATION_TYPES, AssetType

from . import scraper as scraper_api
from .boundary import BEST_EFFORT_ERRORS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.assets.texpack_slots import AssetKey

    from .scraper import CacheScraperLike

_NETWORK_RETRY_BASE_SECONDS: Final = 120.0
_NETWORK_RETRY_MAX_SECONDS: Final = 15 * 60.0
_HTTP_RETRY_SECONDS: Final = 15 * 60.0

_ANIMATION_EXTENSIONS: Final = frozenset({'.rbxm', '.rbxmx'})


def is_texturepack_manifest(path: str) -> bool:
    """Whether a downloaded file is TexturePack XML rather than map content."""
    try:
        with Path(path).open('rb') as replacement_file:
            head = replacement_file.read(2048).lower()
    except OSError:
        return False
    return b'<texturepack_version>' in head


@dataclass(slots=True)
class _PrecheckTally:
    public: int = 0
    private: int = 0
    failed: int = 0
    network_deferred: set[int] = field(default_factory=set[int])


class ReplacementPrecheck:
    """Accessibility checks and local copies of ID-to-ID replacement targets.

    Parameters
    ----------
    replacements
        Returns the current replacement maps.
    scraper
        Returns the wired cache scraper, or None before it is set.
    """

    def __init__(
        self,
        replacements: Callable[[], ReplacementMaps],
        scraper: Callable[[], CacheScraperLike | None],
    ) -> None:
        self.predownload_dir = APP_CACHE_DIR / 'predownloaded'
        self._replacements = replacements
        self._scraper = scraper

        # Replacement ID to local file, for private targets and animations
        self.predownloaded: dict[int, str] = {}
        self.checked_public: set[int] = set()

        # Targets being checked now, and when failed ones may be checked again
        self._lock = Lock()
        self.in_progress: set[int] = set()
        self.retry_after: dict[int, float] = {}
        self.network_failures = 0

    #
    # Lookups
    #

    def local_replacement(self, replacement_id: object) -> str | None:
        """Return a predownloaded copy usable as a whole-asset local file."""
        if not str(replacement_id).isdigit():
            return None
        local = self.predownloaded.get(int(str(replacement_id)))
        if local is None or is_texturepack_manifest(local):
            return None
        return local

    def local_copy(self, asset_id: int) -> str | None:
        """Return a local copy of an asset, downloading it when there is none yet.

        An asset that could not be downloaded is left alone for a while, as
        every batch asks for it again.
        """
        known = self.predownloaded.get(asset_id)
        if known is not None:
            return known

        # Otherwise download it once into the predownload folder
        path = self.predownload_dir / f'{asset_id}.dat'
        if path.exists():
            return str(path)
        scraper = self._scraper()
        if scraper is None or self._is_cooling_down(asset_id):
            return None
        log_buffer.log('Replacer', f'Downloading asset {asset_id} for local conversion...')
        data, status = scraper_api.fetch_asset(
            scraper, asset_id, extra_headers=scraper_api.auth_headers(scraper)
        )
        if not data:
            self._retry_download_later(asset_id, status)
            return None
        return str(path) if self._save(asset_id, path, data) else None

    @staticmethod
    def _save(asset_id: int, path: Path, data: bytes) -> bool:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with replacing(path) as partial:
                partial.write_bytes(data)
        except OSError as exc:
            log_buffer.log('Replacer', f'Failed to save asset {asset_id}: {exc}')
            return False
        return True

    def _is_known(self, target_id: int) -> bool:
        """Whether a target was found public, or still has its local copy."""
        if target_id in self.checked_public:
            return True
        local = self.predownloaded.get(target_id)
        return local is not None and Path(local).exists()

    def needs_check(self, replacement_ids: Iterable[int]) -> bool:
        """Whether any target has not been checked and is not cooling down."""
        now = time.monotonic()
        with self._lock:
            return any(
                target not in self.in_progress
                and not self._is_known(target)
                and self.retry_after.get(target, 0.0) <= now
                for target in replacement_ids
            )

    #
    # Precheck
    #

    def run(self) -> None:
        """Check every ID replacement target and predownload the private ones.

        Called on a background thread at proxy startup. For each target:

        - 200: public, the normal ID swap works, unless it is an animation
          that needs a local copy for rig conversion.
        - 403: private, downloaded through a place that can access it.
        - 404: deleted or invalid, logged and retried later.
        """
        scraper = self._scraper()
        if scraper is None:
            log_buffer.log('Replacer', 'No scraper wired — skipping replacement precheck')
            return
        maps = self._replacements()
        self._prefetch_texpack_layouts(scraper, maps)
        replacements = maps[0]
        if not replacements:
            return
        targets = self._claim_targets(replacements.values())
        if not targets:
            return

        log_buffer.log('Replacer', f'Pre-checking {format_count(targets, "replacement asset")}...')
        tally = _PrecheckTally()
        try:
            self._check_targets(scraper, sorted(targets), replacements, tally)
        except BEST_EFFORT_ERRORS as exc:
            log_buffer.log('Replacer', f'Replacement precheck could not start: {exc}')
            tally.network_deferred.update(targets)
        finally:
            retry_seconds = self._release_targets(targets, tally.network_deferred)
        if tally.network_deferred:
            log_buffer.log(
                'Replacer',
                f'Paused replacement precheck after a network failure; '
                f'{len(tally.network_deferred)} target(s) deferred for '
                f'{retry_seconds:.0f}s',
            )
        log_buffer.log(
            'Replacer',
            f'Pre-check complete: {tally.public} public, {tally.private} private '
            f'(pre-downloaded), {tally.failed} failed',
        )

    def _check_targets(
        self,
        scraper: CacheScraperLike,
        targets: list[int],
        replacements: Mapping[AssetKey, int],
        tally: _PrecheckTally,
    ) -> None:
        """Check each target, putting off the rest once the network fails."""
        self.predownload_dir.mkdir(parents=True, exist_ok=True)
        headers = scraper_api.auth_headers(scraper, wait=True)
        for index, target_id in enumerate(targets):
            try:
                reached = self._check_target(scraper, target_id, replacements, headers, tally)
            except BEST_EFFORT_ERRORS as exc:
                log_buffer.log('Replacer', f'Checking replacement asset {target_id} failed: {exc}')
                tally.failed += 1
                self._retry_later(target_id, _HTTP_RETRY_SECONDS)
                continue
            if not reached:
                tally.network_deferred.update(targets[index:])
                return

    def _claim_targets(self, replacement_ids: Iterable[int]) -> set[int]:
        """Take the unknown targets that are neither being checked nor cooling down.

        A failed target used to become unknown again at once, so the first
        asset batch could restart every startup probe while the network was
        still failing.
        """
        now = time.monotonic()
        with self._lock:
            targets = {
                int(target)
                for target in replacement_ids
                if int(target) not in self.in_progress
                and self.retry_after.get(int(target), 0.0) <= now
                and not self._is_known(int(target))
            }
            self.in_progress.update(targets)
        return targets

    def _release_targets(self, targets: set[int], network_deferred: set[int]) -> float:
        """Finish a run, backing off exponentially after repeated network failures."""
        with self._lock:
            self.in_progress.difference_update(targets)
            if network_deferred:
                self.network_failures += 1
                exponent = min(self.network_failures - 1, 3)
                retry_seconds = min(
                    _NETWORK_RETRY_BASE_SECONDS * (2**exponent), _NETWORK_RETRY_MAX_SECONDS
                )
            else:
                self.network_failures = 0
                retry_seconds = _NETWORK_RETRY_BASE_SECONDS
            retry_at = time.monotonic() + retry_seconds
            for target_id in network_deferred:
                self.retry_after[target_id] = retry_at
        return retry_seconds

    def _retry_later(self, target_id: int, seconds: float) -> None:
        with self._lock:
            self.retry_after[target_id] = time.monotonic() + seconds

    def _retry_download_later(self, target_id: int, status: int | None) -> None:
        """Pause a failed download, for longer if the server answered it."""
        self._retry_later(
            target_id, _NETWORK_RETRY_BASE_SECONDS if status is None else _HTTP_RETRY_SECONDS
        )

    def _is_cooling_down(self, target_id: int) -> bool:
        with self._lock:
            return self.retry_after.get(target_id, 0.0) > time.monotonic()

    def _check_target(
        self,
        scraper: CacheScraperLike,
        target_id: int,
        replacements: Mapping[AssetKey, int],
        headers: dict[str, str] | None,
        tally: _PrecheckTally,
    ) -> bool:
        """Check one target, returning False when the network itself failed."""
        local_path = self.predownload_dir / f'{target_id}.dat'

        # A previous session's file is trusted only once the check below shows
        # the target needs a local route. Public non-animation assets must stay
        # ID swaps, otherwise TexturePack XML is served as texture bytes
        legacy_path = self.predownload_dir / f'{target_id}.bin'
        if legacy_path.exists() and legacy_path.stat().st_size > 0:
            legacy_path.rename(local_path)

        # The cookie authenticates the API call; a 200 means anyone can download it
        data, status = scraper_api.https_get_status(
            scraper,
            'assetdelivery.roblox.com',
            f'/v1/asset/?id={target_id}',
            extra_headers=dict(headers) if headers else None,
        )
        if data:
            self._keep_public(target_id, data, local_path, replacements)
            tally.public += 1
            return True

        if status == 403:
            return self._predownload_private(scraper, target_id, local_path, headers, tally)

        # Anything else is a failure, and no status at all is a network failure
        reason = 'not found (404)' if status == 404 else f'returned status {status}'
        log_buffer.log('Replacer', f'Replacement asset {target_id} {reason} — skipping')
        tally.failed += 1
        if status is None:
            return False
        self._retry_later(target_id, _HTTP_RETRY_SECONDS)
        return True

    def _keep_public(
        self, target_id: int, data: bytes, local_path: Path, replacements: Mapping[AssetKey, int]
    ) -> None:
        """Record a public target, keeping a copy only when an animation rule needs one."""
        needs_rig_conversion = any(
            value == target_id and self.is_animation_key(key) for key, value in replacements.items()
        )
        if not needs_rig_conversion:
            self.predownloaded.pop(target_id, None)
        if not needs_rig_conversion or not self._save(target_id, local_path, data):
            self.checked_public.add(target_id)
            return
        self.predownloaded[target_id] = str(local_path)
        log_buffer.log(
            'Replacer',
            f'Cached public animation {target_id} for rig conversion ({len(data)} bytes)',
        )

    def _predownload_private(
        self,
        scraper: CacheScraperLike,
        target_id: int,
        local_path: Path,
        headers: dict[str, str] | None,
        tally: _PrecheckTally,
    ) -> bool:
        """Download a private target through a place, returning False on a network failure."""
        if local_path.exists() and local_path.stat().st_size > 0:
            self.predownloaded[target_id] = str(local_path)
            tally.private += 1
            log_buffer.log('Replacer', f'Reusing cached private pre-download for {target_id}')
            return True

        log_buffer.log('Replacer', f'Replacement asset {target_id} is private, pre-downloading...')
        data, status = scraper_api.fetch_asset(scraper, target_id, extra_headers=headers)
        if not data:
            log_buffer.log(
                'Replacer',
                f'Could not pre-download private asset {target_id} (status {status})',
            )
            tally.failed += 1
            self._retry_download_later(target_id, status)
            return status is not None
        if not self._save(target_id, local_path, data):
            tally.failed += 1
            return True
        self.predownloaded[target_id] = str(local_path)
        tally.private += 1
        log_buffer.log('Replacer', f'Pre-downloaded private asset {target_id} ({len(data)} bytes)')
        return True

    def _prefetch_texpack_layouts(self, scraper: CacheScraperLike, maps: ReplacementMaps) -> None:
        """Fetch the XML layout of packs that rules target by ORM channel (index 2+)."""
        replacements, removals, cdn_replacements, local_replacements = maps
        keys = {
            *(
                key
                for key, value in replacements.items()
                if normalize_asset_id(value) not in {0, 1}
            ),
            *cdn_replacements,
            *local_replacements,
            *removals,
        }
        parent_ids: set[int] = set()
        for key in keys:
            if not isinstance(key, str) or ':' not in key:
                continue
            parent, index = key.split(':', 1)
            if parent.isdigit() and index.isdigit() and int(index) >= 2:
                parent_ids.add(int(parent))
        for parent_id in sorted(parent_ids):
            log_buffer.log(
                'TexPackTrace',
                f'Precheck: fetching TexturePack XML layout for pack {parent_id} '
                'because a slot >=2 rule exists',
            )
            scraper.prefetch_texpack_layout(parent_id)

    #
    # Animations
    #

    def is_animation_asset(self, asset_id: int) -> bool:
        """Check whether an asset ID is an animation type via the economy API."""
        scraper = self._scraper()
        if scraper is None:
            return False
        try:
            data = scraper_api.https_get(
                scraper,
                'economy.roblox.com',
                f'/v2/assets/{asset_id}/details',
                extra_headers=scraper_api.auth_headers(scraper),
            )
            if data:
                info = json.loads(data)
                return int(info.get('AssetTypeId', -1)) in ANIMATION_TYPES
        except OSError, RuntimeError, TypeError, ValueError:
            pass
        return False

    def is_animation_key(self, key: object) -> bool:
        """Whether a replacement key targets an animation asset."""
        if isinstance(key, str):
            if key in VIRTUAL_ANIMATION_RIGS:
                return True

            # Named animation types match only their canonical spelling
            asset_type = AssetType.from_name(key)
            if asset_type is not None and asset_type.is_animation and asset_type.name == key:
                return True

            # TexturePack slot keys such as "12345:2" are never animations
            if ':' in key:
                return False

        # A numeric asset ID is looked up through the economy API
        if not isinstance(key, int | str) or isinstance(key, bool):
            return False
        try:
            asset_id = int(key)
        except TypeError, ValueError:
            return False
        return self.is_animation_asset(asset_id)

    def animation_paths(self) -> list[str]:
        """Local replacement files that are animations, for rig pre-conversion.

        A file counts by its rule key, its extension, its asset type from the
        economy API or, last, being a Roblox document at all.
        """
        paths: dict[str, None] = {}
        for key, path_value in self._replacements()[3].items():
            local_path = str(path_value)
            if local_path in paths:
                continue
            if Path(local_path).suffix.lower() in _ANIMATION_EXTENSIONS or self.is_animation_key(
                key
            ):
                paths[local_path] = None

        # The precheck may add to these meanwhile, as the lookups below take a while
        for replacement_id, path_value in list(self.predownloaded.items()):
            local_path = str(path_value)
            if local_path in paths:
                continue
            if Path(local_path).suffix.lower() in _ANIMATION_EXTENSIONS or self.is_animation_asset(
                int(replacement_id)
            ):
                paths[local_path] = None
                continue
            # Any document may be an animation; rig detection weeds out the rest
            if classify(Path(local_path)).is_document:
                paths[local_path] = None
        return list(paths)
