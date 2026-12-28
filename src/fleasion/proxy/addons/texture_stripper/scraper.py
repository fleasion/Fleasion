"""The parts of the cache scraper the stripper uses, and remote downloads."""

from __future__ import annotations

import filecmp
import time
from dataclasses import dataclass, field
from http.client import HTTPException
from threading import BoundedSemaphore, Lock, Thread
from typing import TYPE_CHECKING, Final, Literal, Protocol, overload

from fleasion.cache.atomic_files import replacing
from fleasion.utils import APP_CACHE_DIR, log_buffer
from fleasion.utils.net.http import http_download_to

from .boundary import dynamic_boundary

if TYPE_CHECKING:
    from pathlib import Path

_DOWNLOAD_USER_AGENT: Final = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/120.0.0.0 Safari/537.36'
)


class CacheManagerLike(Protocol):
    def get_texturepack_slot_path(self, asset_id: str | int, slot: int) -> Path: ...


class CacheScraperLike(Protocol):
    """Roblox API access and TexturePack layouts from the cache scraper."""

    @property
    def cache_manager(self) -> CacheManagerLike: ...

    @property
    def texpack_subasset_lookup(self) -> dict[int, tuple[tuple[int, int], ...]]: ...

    def prefetch_texpack_layout(self, parent_id: int) -> None: ...
    def get_roblosecurity(self, *, wait: bool = False) -> str | None: ...
    def fetch_asset_with_place_id_retry(
        self,
        asset_id: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[bytes | None, int | None]: ...

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        return_status: Literal[False] = False,
    ) -> bytes | None: ...

    @overload
    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
        return_status: Literal[True],
    ) -> tuple[bytes | None, int | None]: ...


#
# Scraper calls
#


def auth_headers(scraper: CacheScraperLike, *, wait: bool = False) -> dict[str, str] | None:
    """Cookie headers for an authenticated Roblox API call, or None without a cookie."""
    with dynamic_boundary:
        cookie = scraper.get_roblosecurity(wait=wait)
    return {'Cookie': f'.ROBLOSECURITY={cookie};'} if cookie else None


def https_get(
    scraper: CacheScraperLike,
    hostname: str,
    path: str,
    extra_headers: dict[str, str] | None = None,
) -> bytes | None:
    with dynamic_boundary:
        return scraper.https_get(hostname, path, extra_headers=extra_headers)


def https_get_status(
    scraper: CacheScraperLike,
    hostname: str,
    path: str,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bytes | None, int | None]:
    with dynamic_boundary:
        return scraper.https_get(hostname, path, extra_headers=extra_headers, return_status=True)


def fetch_asset(
    scraper: CacheScraperLike,
    asset_id: int,
    *,
    extra_headers: dict[str, str] | None = None,
) -> tuple[bytes | None, int | None]:
    """Download an asset, retrying through a place that can access private ones."""
    with dynamic_boundary:
        return scraper.fetch_asset_with_place_id_retry(
            str(asset_id), extra_headers=dict(extra_headers) if extra_headers else None
        )


#
# Remote files
#


_DOWNLOAD_ERRORS: Final = (HTTPException, OSError, RuntimeError, ValueError)

DOWNLOAD_RETRY_SECONDS: Final = 5 * 60.0
"""How long a failed download is taken to fail again, so a dead URL holds up only one batch.

It can take a minute to fail, so a pause that short would leave batches waiting most of the time.
"""

_REFRESH_THREADS: Final = BoundedSemaphore(4)
"""Limits how many earlier downloads are refreshed at once."""


@dataclass(slots=True)
class _Download:
    """What this run knows of one downloaded file."""

    lock: Lock = field(default_factory=Lock)
    """Held while downloading, so requests for the same URL share the result."""

    fresh: bool = False
    """Whether the file was downloaded in this run, or is being refreshed."""

    retry_at: float = 0.0


_downloads: dict[Path, _Download] = {}


def download_remote_file(url: str, dest: Path, label: str) -> bool:
    """Download a URL to ``dest`` once per run.

    A file from an earlier run is used at once and refreshed in the
    background, as its URL may serve something else by now.
    """
    state = _downloads.setdefault(dest, _Download())
    with state.lock:
        if not dest.exists():
            if time.monotonic() < state.retry_at:
                return False
            state.fresh = _download(url, dest, label)
            if not state.fresh:
                state.retry_at = time.monotonic() + DOWNLOAD_RETRY_SECONDS
            return state.fresh

        is_stale = not state.fresh
        state.fresh = True
    if is_stale:
        Thread(
            target=_refresh, args=(url, dest, label), name='ReplacementRefresh', daemon=True
        ).start()
    return True


def _download(url: str, dest: Path, label: str) -> bool:
    log_buffer.log('Downloader', f'Downloading remote {label}: {url}')
    try:
        APP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with replacing(dest) as partial:
            http_download_to(url, partial, timeout=30, headers={'User-Agent': _DOWNLOAD_USER_AGENT})
    except _DOWNLOAD_ERRORS as exc:
        log_buffer.log('Downloader', f'Failed to download {label}: {exc}')
        return False
    log_buffer.log('Downloader', f'Saved {label}: {dest.name}')
    return True


def _refresh(url: str, dest: Path, label: str) -> None:
    """Download a file again, replacing it only if its contents changed."""
    try:
        with _REFRESH_THREADS, replacing(dest) as partial:
            http_download_to(url, partial, timeout=30, headers={'User-Agent': _DOWNLOAD_USER_AGENT})

            # Converted copies are named after the file's times, so an equal file must stay
            if filecmp.cmp(partial, dest, shallow=False):
                partial.unlink()
                return
    except _DOWNLOAD_ERRORS as exc:
        log_buffer.log('Downloader', f'Keeping the earlier {label}, as it cannot be updated: {exc}')
        return
    log_buffer.log('Downloader', f'Updated {label}: {dest.name}')
