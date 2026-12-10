"""The parts of the cache scraper the stripper uses, and remote downloads."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal, Protocol, overload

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
    def texpack_subasset_lookup(self) -> dict[int, tuple[int, int]]: ...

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


def download_remote_file(url: str, dest: Path, label: str) -> bool:
    """Download a URL to ``dest`` once, reusing an earlier download."""
    try:
        APP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            return True
        log_buffer.log('Downloader', f'Downloading remote {label}: {url}')
        http_download_to(url, dest, timeout=30, headers={'User-Agent': _DOWNLOAD_USER_AGENT})
    except (OSError, RuntimeError, ValueError) as exc:
        log_buffer.log('Downloader', f'Failed to download {label}: {exc}')
        return False
    log_buffer.log('Downloader', f'Saved {label}: {dest.name}')
    return True
