"""Queue the route for one batch entry, converting its replacement on the way.

The CDN request that follows must be answered at once, so slow work happens
here, while the batch request is rewritten: remote files are downloaded,
TexturePack maps become KTX2 and mesh replacements become OBJ intermediaries.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from fleasion.proxy.assets.texpack_slots import slot_label
from fleasion.utils import APP_CACHE_DIR, log_buffer

from . import converters, meshes, textures
from .boundary import BEST_EFFORT_ERRORS
from .routes import RouteAction
from .scraper import download_remote_file

if TYPE_CHECKING:
    from .routes import PendingValue, RouteTable


class EntryRouter:
    """Queue local and CDN replacement routes in a route table."""

    def __init__(self, routes: RouteTable) -> None:
        self._routes = routes

    #
    # CDN replacements
    #

    def route_cdn(
        self,
        request_key: str,
        asset_id: object,
        cdn_url: str,
        *,
        is_solidmodel: bool,
        is_texpack: bool = False,
        map_index: int | None = None,
    ) -> None:
        """Queue a CDN URL replacement, downloading it when it needs converting."""
        ext = Path(urlparse(cdn_url).path).suffix.lower()
        url_hash = hashlib.md5(cdn_url.encode(), usedforsecurity=False).hexdigest()
        local_cache = APP_CACHE_DIR / f'{url_hash}{ext}'
        if is_texpack:
            log_buffer.log(
                'TexPackTrace',
                f'Queue CDN TexturePack route req={request_key} aid={asset_id} '
                f'ext={ext or "none"} url={textures.short_label(cdn_url)}',
            )

        # Meshes and SolidModels need a local OBJ intermediary
        if ext == '.obj':
            self._route_downloaded_obj(
                request_key, cdn_url, local_cache, is_solidmodel=is_solidmodel
            )
        elif ext == '.mesh' and is_solidmodel:
            obj = (
                meshes.to_obj(local_cache, 'mesh', f'SolidModel CDN {asset_id}')
                if download_remote_file(cdn_url, local_cache, '.mesh')
                else None
            )
            self._routes.queue(
                request_key, (RouteAction.SOLID, str(obj)) if obj else (RouteAction.CDN, cdn_url)
            )
        elif ext == '.mesh':
            self._routes.queue(request_key, (RouteAction.CDN, cdn_url))
            log_buffer.log('CDN', f'Queued direct .mesh redirect for {asset_id}')
        elif ext == '.bin':
            self._route_downloaded_bin(
                request_key, asset_id, cdn_url, local_cache, is_solidmodel=is_solidmodel
            )

        # TexturePack maps that are not KTX2 yet are converted like local files
        elif is_texpack and ext != '.ktx2':
            self._route_downloaded_map(
                request_key,
                asset_id,
                cdn_url,
                local_cache,
                is_solidmodel=is_solidmodel,
                map_index=map_index,
            )
        else:
            self._routes.queue(request_key, (RouteAction.CDN, cdn_url))
            log_buffer.log('CDN', f'Queued CDN redirect for {asset_id}')

    def _route_downloaded_obj(
        self, request_key: str, cdn_url: str, local_cache: Path, *, is_solidmodel: bool
    ) -> None:
        if not download_remote_file(cdn_url, local_cache, '.obj'):
            self._routes.queue(request_key, (RouteAction.CDN, cdn_url))
            return
        kind = RouteAction.SOLID_OBJ if is_solidmodel else RouteAction.LOCAL
        self._routes.queue(request_key, (kind, str(local_cache)))

    def _route_downloaded_bin(
        self,
        request_key: str,
        asset_id: object,
        cdn_url: str,
        local_cache: Path,
        *,
        is_solidmodel: bool,
    ) -> None:
        kind = RouteAction.SOLID if is_solidmodel else RouteAction.LOCAL
        if not download_remote_file(cdn_url, local_cache, '.bin'):
            self._routes.queue(request_key, (RouteAction.CDN, cdn_url))
        elif not meshes.is_csgmdl_bin(local_cache):
            self._routes.queue(request_key, (kind, str(local_cache)))
        elif obj := meshes.to_obj(local_cache, 'bin', f'CDN {asset_id}'):
            self._routes.queue(request_key, (kind, str(obj)))
        else:
            log_buffer.log('CDN', f'{asset_id}: CSGMDL conversion failed, redirecting to CDN')
            self._routes.queue(request_key, (RouteAction.CDN, cdn_url))

    def _route_downloaded_map(
        self,
        request_key: str,
        asset_id: object,
        cdn_url: str,
        local_cache: Path,
        *,
        is_solidmodel: bool,
        map_index: int | None,
    ) -> None:
        if not download_remote_file(cdn_url, local_cache, 'CDN TexPack Map'):
            log_buffer.log(
                'TexPackTrace',
                f'CDN TexturePack map download failed for aid={asset_id}; '
                'falling back to CDN redirect',
            )
            self._routes.queue(request_key, (RouteAction.CDN, cdn_url))
            log_buffer.log('CDN', f'Queued CDN redirect for {asset_id}')
            return
        log_buffer.log(
            'TexPackTrace',
            f'Downloaded CDN TexturePack map for local conversion aid={asset_id} '
            f'file={local_cache.name}',
        )
        self.route_local(
            request_key,
            asset_id,
            str(local_cache),
            is_solidmodel=is_solidmodel,
            is_texpack=True,
            map_index=map_index,
        )

    #
    # Local replacements
    #

    def route_local(
        self,
        request_key: str,
        asset_id: object,
        local_path: str,
        *,
        is_solidmodel: bool,
        is_texpack: bool = False,
        source_key: object | None = None,
        map_index: int | None = None,
    ) -> None:
        """Queue a local file replacement, converting it for its asset type."""
        original = Path(local_path)
        if is_texpack:
            log_buffer.log(
                'TexPackTrace',
                f'Queue local TexturePack route req={request_key} aid={asset_id} '
                f'key={source_key} slot={slot_label(map_index)} input={original.name} '
                f'ext={original.suffix.lower() or "none"}',
            )
        path = self._texpack_ktx2(original, map_index) if is_texpack else original

        def log_queued(label: str = 'Queued local') -> None:
            details: list[str] = []
            if source_key is not None:
                details.append(f'key={source_key}')
            if map_index is not None:
                details.append(f'slot={map_index}')
            if is_texpack:
                details.append(f'file={path.name}')
                if path != original:
                    details.append(f'from={original.name}')
            suffix = f' ({", ".join(details)})' if details else ''
            log_buffer.log('Local', f'{label} for {asset_id}{suffix}')

        ext = path.suffix.lower()
        if is_solidmodel:
            self._routes.queue(request_key, self._solidmodel_route(path, asset_id))
        elif ext == '.bin' and meshes.is_csgmdl_bin(path):
            obj = meshes.to_obj(path, 'bin', f'Mesh {asset_id}')
            if obj is None:
                log_queued('Failed to convert CSGMDL; serving .bin as-is')
            self._routes.queue(request_key, (RouteAction.LOCAL, str(obj or path)))
        elif ext == '.bin':
            log_queued('Queued local .bin (not CSGMDL)')
            self._routes.queue(request_key, (RouteAction.LOCAL, str(path)))
        else:
            self._routes.queue(request_key, (RouteAction.LOCAL, str(path)))
            log_queued()

    @staticmethod
    def _solidmodel_route(path: Path, asset_id: object) -> PendingValue:
        """Pick how a SolidModel serves a local file: inject an OBJ, or the file itself."""
        ext = path.suffix.lower()
        context = f'SolidModel {asset_id}'
        if ext == '.obj':
            return RouteAction.SOLID_OBJ, str(path)
        if ext == '.mesh':
            obj = meshes.to_obj(path, 'mesh', context)
        elif ext == '.bin' and meshes.is_csgmdl_bin(path):
            obj = meshes.to_obj(path, 'bin', context)
        elif ext == '.rbxmx':
            obj = meshes.to_obj(path, 'rbxmx', context)
        else:
            obj = None
        return (RouteAction.SOLID, str(obj)) if obj else (RouteAction.LOCAL, str(path))

    @staticmethod
    def _texpack_ktx2(path: Path, map_index: int | None) -> Path:
        """Return a KTX2 version of a TexturePack map, or the input on failure."""
        mode = textures.mipmap_mode(map_index)
        ext = path.suffix.lower()
        if ext == '.ktx':
            return path
        if ext == '.ktx2':
            converted = textures.normalize_rgba8_ktx2(path, mipmap_mode=mode)
            label = 'Local TexturePack RGBA8 KTX2 normalized'
        else:
            try:
                converted = converters.image_to_ktx2_path(path, mipmap_mode=mode)
            except BEST_EFFORT_ERRORS as exc:
                log_buffer.log('Local', f'Failed to convert {path.name} to KTX2: {exc}')
                log_buffer.log(
                    'TexPackTrace', f'Local TexturePack conversion failed for {path.name}: {exc}'
                )
                return path
            converted = textures.normalize_rgba8_ktx2(converted, mipmap_mode=mode)
            label = 'Local TexturePack conversion selected'
        if converted != path or ext != '.ktx2':
            log_buffer.log(
                'TexPackTrace',
                f'{label} output={converted.name} from={path.name} slot={slot_label(map_index)}',
            )
        return converted
