"""Cache manager for storing and organizing intercepted Roblox assets."""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import zlib
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Protocol, cast

lazy import requests
lazy from libfleasion.asset import AssetKind, classify

from fleasion.utils import CONFIG_DIR, log_buffer
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.utils.roblox.auth import get_roblosecurity
lazy from libfleasion import animation, compression, csg, mesh, rbx, texture

from .asset_content import AssetContent, content_of, document_kind, payload_override
from .export_formats import (
    CONVERSIONS,
    ExportFormat,
    convert_document,
    document_formats,
    in_menu_order,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from .types import AssetEntry, CacheIndex, CacheStats


def _export_boundary[T](action: Callable[[], T], *, category: str, message: str, fallback: T) -> T:
    try:
        return action()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
        log_buffer.log(category, f'{message}: {exc}')
        return fallback


class _ExportConfig(Protocol):
    @property
    def export_naming(self) -> Sequence[str]: ...


class _CacheScraper(Protocol):
    def get_roblosecurity(self, *, wait: bool = False) -> str | None: ...

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, *, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes | None, int | None]: ...


# Use orjson if available (2-3x faster), fallback to json
try:
    import orjson

    def json_dumps(obj: object, *, indent: int | None = None) -> str:
        # orjson doesn't support indent parameter in the same way, but we can do it for pretty-print
        if indent:
            return orjson.dumps(obj, option=orjson.OPT_INDENT_2).decode('utf-8')
        return orjson.dumps(obj).decode('utf-8')

    def json_loads(data: str | bytes | bytearray) -> object:
        return orjson.loads(data)
except ImportError:
    import json

    def json_dumps(obj: object, *, indent: int | None = None) -> str:
        return json.dumps(obj, indent=indent)

    def json_loads(data: str | bytes | bytearray) -> object:
        return json.loads(data)


_PROBED_TYPES: Final = frozenset({AssetType.Image, AssetType.Mesh, AssetType.Decal})
"""The types whose payloads are probed for another content, as Roblox's metadata gets them wrong."""

_FIXED_EXTENSIONS: Final[Mapping[int, str]] = {
    AssetType.SolidModel: '.bin',
    AssetType.FontFamily: '.json',
}
"""The extensions some types' bytes are written with, whatever they look like."""

_LEGACY_CONTENTS: Final[Mapping[str, AssetContent]] = {
    'Image': AssetContent.IMAGE,
    'Mesh': AssetContent.MESH,
    'Audio': AssetContent.AUDIO,
    'Json': AssetContent.JSON,
    'RBXM/RBXMX': AssetContent.DOCUMENT,
}
"""The ``detected_type`` names older indexes stored, by the content each meant."""


def entry_content(entry: Mapping[str, object]) -> AssetContent | None:
    """What an index entry or asset record says its payload holds in place of its type, or None."""
    value = entry.get('content')
    if not isinstance(value, str):
        return None
    try:
        return AssetContent(value)
    except ValueError:
        return None


def _migrated(index: CacheIndex) -> CacheIndex:
    """An index with the ``detected_type`` names older versions stored turned into contents."""
    for entry in index.get('assets', {}).values():
        legacy = cast('dict[str, object]', entry).pop('detected_type', None)
        content = _LEGACY_CONTENTS.get(legacy) if isinstance(legacy, str) else None
        if content is not None and 'content' not in entry:
            entry['content'] = content.value
    return index


@dataclass(frozen=True, slots=True)
class _ExportJob:
    """One asset on its way out: its payload, and where it is written."""

    data: bytes
    """The payload, decompressed, which converters read."""

    asset_id: str
    """The asset's ID."""

    asset_type: int
    """The asset's Roblox type ID."""

    kind: AssetKind
    """What the payload is."""

    directory: Path
    """The folder the export goes into."""

    filename: str
    """The export's file name, without its extension."""

    strict: bool = False
    """Whether a failed conversion raises, rather than writing the payload as it is."""

    def path(self, extension: str) -> Path:
        """The export's path with an extension."""
        return self.directory / f'{self.filename}{extension}'

    def write(self, extension: str, data: bytes) -> Path:
        """Write data as the export, with an extension."""
        path = self.path(extension)
        path.write_bytes(data)
        return path


class CacheManager:
    """Manages cached Roblox assets organized by type."""

    def __init__(self, app_config: _ExportConfig | None = None) -> None:
        """Initialize cache manager."""
        self.cache_dir = CONFIG_DIR / 'FleasionNT' / 'Cache'
        self.export_dir = CONFIG_DIR / 'FleasionNT' / 'Exports'
        self.index_file = self.cache_dir / 'index.json'
        self.app_config = app_config
        self._lock = threading.Lock()

        # Cache scraper for asset downloads (optional, set by ProxyMaster)
        self._cache_scraper: _CacheScraper | None = None

        # Debounced index writes: reduce disk I/O by batching writes
        # Instead of writing on every store_asset(), we schedule a write 500ms in the future
        # If another write comes in before 500ms, we cancel the pending one and reschedule
        self._index_dirty = False
        self._index_commit_timer: threading.Timer | None = None

        # LRU cache for asset reads (256 assets max ~50-100MB depending on size)
        # This drastically speeds up repeated lookups during preview, search, export operations
        self._asset_cache: dict[str, bytes] = {}
        self._asset_cache_lock = threading.Lock()
        self._asset_cache_maxsize = 256

        # The formats found for each asset, by its ID, type and hash
        self._export_formats: dict[tuple[str, int, str], frozenset[ExportFormat]] = {}

        # Create cache directory structure
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)

        # Load or create index
        self.index: CacheIndex = self._load_index()

    def set_scraper(self, scraper: _CacheScraper) -> None:
        """Set the cache scraper for private asset downloads."""
        self._cache_scraper = scraper

    def _load_index(self) -> CacheIndex:
        """Load cache index from disk."""
        if self.index_file.exists():
            try:
                with self.index_file.open('r', encoding='utf-8') as f:
                    return _migrated(cast('CacheIndex', json_loads(f.read())))
            except (
                ValueError,
                OSError,
            ):  # ValueError for orjson, JSONDecodeError for json
                pass
        return {'assets': {}, 'version': '1.0'}

    def update_asset_timestamps(self, timestamps: Mapping[str, str]) -> None:
        with self._lock:
            for asset_key, cached_at in timestamps.items():
                entry = self.index['assets'].get(asset_key)
                if entry is not None:
                    entry['cached_at'] = cached_at
            self._schedule_index_commit()

    def save_index(self) -> None:
        self._save_index()

    def detect_extension(self, data: bytes, asset_type: int) -> str:
        return self._detect_extension(data, asset_type)

    def _save_index(self) -> None:
        """Save cache index to disk (called by debounced timer)."""
        try:
            with self.index_file.open('w', encoding='utf-8') as f:
                f.write(json_dumps(self.index, indent=2))
        except OSError as e:
            log_buffer.log('Scraper', f'Failed to save cache index: {e}')

    def _schedule_index_commit(self) -> None:
        """Schedule index write with debouncing (500ms delay).

        If _index_dirty is already True and a timer is pending, cancel it and reschedule.
        This reduces disk writes from 1000+ per scraping to ~20 when caching thousands of assets.
        """
        if self._index_commit_timer is not None:
            self._index_commit_timer.cancel()

        self._index_dirty = True
        self._index_commit_timer = threading.Timer(0.5, self._flush_index)
        self._index_commit_timer.daemon = True
        self._index_commit_timer.start()

    def _flush_index(self) -> None:
        """Internal method called by timer to actually write the index."""
        with self._lock:
            if self._index_dirty:
                self._save_index()
                self._index_dirty = False
            self._index_commit_timer = None

    def get_asset_type_name(self, type_id: int) -> str:
        """Get asset type name from ID, or ``Unknown(<id>)`` for an ID this does not know."""
        asset_type = AssetType.of(type_id)
        return f'Unknown({type_id})' if asset_type is None else asset_type.name

    def get_asset_path(self, asset_id: str, asset_type: int) -> Path:
        """Get storage path for an asset."""
        type_name = self.get_asset_type_name(asset_type)
        type_dir = self.cache_dir / type_name
        type_dir.mkdir(exist_ok=True)
        return type_dir / f'{asset_id}.bin'

    def get_raw_asset_path(self, asset_id: str, asset_type: int) -> Path:
        """Get storage path for the raw (pre-conversion) sidecar file."""
        type_name = self.get_asset_type_name(asset_type)
        type_dir = self.cache_dir / type_name
        type_dir.mkdir(exist_ok=True)
        return type_dir / f'{asset_id}.raw'

    def get_texturepack_slot_dir(self) -> Path:
        """Return the persistent cache directory for captured TexturePack slots."""
        slot_dir = self.cache_dir / 'TexturePack' / 'slots'
        slot_dir.mkdir(parents=True, exist_ok=True)
        return slot_dir

    def get_texturepack_slot_path(self, asset_id: str | int, slot: int) -> Path:
        """Return the canonical highest-resolution path for one TexturePack slot."""
        if slot not in {0, 1, 2}:
            msg = f'invalid TexturePack slot: {slot}'
            raise ValueError(msg)
        return self.get_texturepack_slot_dir() / f'{asset_id}_slot{slot}.ktx2'

    def get_texturepack_slot_pack_path(  # ruff: ignore[too-many-positional-parameters]
        self,
        asset_id: str | int,
        slot: int,
        pack_index: int | None,
        quality: int,
        width: int,
        height: int,
        level_count: int,
        digest: str,
    ) -> Path:
        """Return the persistent path for one exact raw Roblox mip-pack response.

        The payload digest is part of the filename on purpose: two captures with
        the same packIndex/dimensions must never overwrite each other.  That makes
        the cache suitable for byte-for-byte codec/mipmap research as well as the
        normal cache viewer/export flow.
        """
        if slot not in {0, 1, 2}:
            msg = f'invalid TexturePack slot: {slot}'
            raise ValueError(msg)
        safe_digest = ''.join(ch for ch in str(digest).lower() if ch in '0123456789abcdef')
        if not safe_digest:
            msg = 'TexturePack mip-pack digest must not be empty'
            raise ValueError(msg)
        pack_label = f'pack{pack_index}' if pack_index is not None else 'packunknown'
        return self.get_texturepack_slot_dir() / (
            f'{asset_id}_slot{slot}_{pack_label}_q{max(0, int(quality))}_'
            f'{max(0, int(width))}x{max(0, int(height))}_mips{max(0, int(level_count))}_'
            f'{safe_digest}.ktx2'
        )

    def get_texturepack_slot_pack_paths(
        self,
        asset_id: str | int,
        slot: int | None = None,
    ) -> list[Path]:
        """List archived raw Roblox mip-pack responses for an asset/slot."""
        if slot is not None and slot not in {0, 1, 2}:
            msg = f'invalid TexturePack slot: {slot}'
            raise ValueError(msg)
        slot_pattern = str(slot) if slot is not None else '?'
        return sorted(self.get_texturepack_slot_dir().glob(f'{asset_id}_slot{slot_pattern}_*.ktx2'))

    def delete_texturepack_slot_files(self, asset_id: str | int) -> int:
        """Delete persistent canonical/archive KTX2 files for one TexturePack."""
        paths = set(self.get_texturepack_slot_pack_paths(asset_id))
        paths.update(self.get_texturepack_slot_path(asset_id, slot) for slot in (0, 1, 2))

        deleted = 0
        for path in paths:
            try:
                if path.exists():
                    path.unlink()
                    deleted += 1
            except OSError as exc:
                log_buffer.log('Scraper', f'Failed to delete TexturePack slot file {path}: {exc}')
        return deleted

    def _record_raw_asset_size(self, asset_id: str, asset_type: int, size: int) -> None:
        with self._lock:
            asset_key = f'{asset_type}_{asset_id}'
            if asset_key in self.index['assets']:
                self.index['assets'][asset_key]['raw_size'] = size
                self._schedule_index_commit()

    def store_raw_asset(self, asset_id: str, asset_type: int, data: bytes) -> bool:
        """
        Store the raw pre-conversion asset bytes as a sidecar file and record
        its size in the index under 'raw_size'.  Used for TexturePack KTX2 files.
        """
        try:
            self.get_raw_asset_path(asset_id, asset_type).write_bytes(data)
            self._record_raw_asset_size(asset_id, asset_type, len(data))
        except (OSError, RuntimeError) as exc:
            log_buffer.log('Scraper', f'Failed to store raw asset {asset_id}: {exc}')
            return False
        else:
            return True

    def get_raw_asset(self, asset_id: str, asset_type: int) -> bytes | None:
        """Return the raw pre-conversion sidecar bytes, or None if not present."""
        try:
            raw_path = self.get_raw_asset_path(asset_id, asset_type)
            if raw_path.exists():
                return raw_path.read_bytes()
        except OSError as e:
            log_buffer.log('Scraper', f'Failed to retrieve raw asset {asset_id}: {e}')
        return None

    def _store_asset_impl(
        self,
        asset_id: str,
        asset_type: int,
        data: bytes,
        url: str,
        metadata: dict[str, object] | None,
    ) -> None:
        asset_path = self.get_asset_path(asset_id, asset_type)
        if len(data) > 10240:  # 10KB threshold
            with gzip.open(asset_path, 'wb') as f:
                f.write(data)
            compressed = True
        else:
            asset_path.write_bytes(data)
            compressed = False

        override = payload_override(asset_type, classify(data))
        type_name = self.get_asset_type_name(asset_type)
        asset_entry: AssetEntry = {
            'id': asset_id,
            'type': asset_type,
            'type_name': type_name,
            'url': url,
            'size': len(data),
            'compressed': compressed,
            'hash': hashlib.sha256(data).hexdigest()[:16],
            'cached_at': datetime.now(UTC).astimezone().replace(tzinfo=None).isoformat(),
            'metadata': metadata or {},
        }
        if override is not None:
            asset_entry['content'] = override.value
            asset_entry['type_name'] = override.type_name or type_name

        with self._lock:
            self.index['assets'][f'{asset_type}_{asset_id}'] = asset_entry
            self._schedule_index_commit()

        with self._asset_cache_lock:
            self._asset_cache.pop(f'{asset_type}_{asset_id}', None)

    def store_asset(
        self,
        asset_id: str,
        asset_type: int,
        data: bytes,
        url: str = '',
        metadata: dict[str, object] | None = None,
    ) -> bool:
        """
        Store an asset in the cache.

        Args:
            asset_id: Asset ID (usually from URL)
            asset_type: Roblox asset type ID
            data: Raw asset data
            url: Original URL
            metadata: Additional metadata

        Returns:
            True if stored successfully
        """
        try:
            self._store_asset_impl(asset_id, asset_type, data, url, metadata)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            log_buffer.log('Scraper', f'Failed to store asset {asset_id}: {exc}')
            return False
        else:
            return True

    def _load_asset_from_disk(self, asset_id: str, asset_type: int, cache_key: str) -> bytes | None:
        asset_path = self.get_asset_path(asset_id, asset_type)
        if not asset_path.exists():
            return None

        asset_info = self.index['assets'].get(cache_key)
        if asset_info is not None and asset_info.get('compressed', False):
            with gzip.open(asset_path, 'rb') as f:
                data = f.read()
        else:
            data = asset_path.read_bytes()

        with self._asset_cache_lock:
            if len(self._asset_cache) >= self._asset_cache_maxsize:
                oldest_key = next(iter(self._asset_cache))
                del self._asset_cache[oldest_key]
            self._asset_cache[cache_key] = data
        return data

    def get_asset(self, asset_id: str, asset_type: int) -> bytes | None:
        """
        Retrieve an asset from cache with LRU in-memory caching.

        Args:
            asset_id: Asset ID
            asset_type: Asset type ID

        Returns:
            Asset data or None if not found
        """
        cache_key = f'{asset_type}_{asset_id}'

        # Check LRU cache first (avoids disk I/O for repeated reads)
        with self._asset_cache_lock:
            if cache_key in self._asset_cache:
                return self._asset_cache[cache_key]

        try:
            data = self._load_asset_from_disk(asset_id, asset_type, cache_key)
        except (EOFError, OSError, zlib.error) as e:
            log_buffer.log('Scraper', f'Failed to retrieve asset {asset_id}: {e}')
            return None
        return data

    def clear_memory_cache(self) -> int:
        """Evict all in-memory asset payloads and return the number removed."""
        with self._asset_cache_lock:
            count = len(self._asset_cache)
            self._asset_cache.clear()
        return count

    def probe_content(self, asset_id: str, asset_type: int) -> AssetContent | None:
        """What a cached payload shows it holds in place of its type, for the types Roblox gets wrong.

        Only Images, Meshes and Decals are probed. Rust reads only the start of
        the file, whether or not it is stored compressed.
        """
        if asset_type not in _PROBED_TYPES:
            return None
        asset_path = self.get_asset_path(asset_id, asset_type)
        if not asset_path.exists():
            return None
        return payload_override(asset_type, classify(asset_path))

    def get_asset_info(self, asset_id: str, asset_type: int) -> AssetEntry | None:
        """Get metadata about a cached asset."""
        asset_key = f'{asset_type}_{asset_id}'
        return self.index['assets'].get(asset_key)

    def set_content(self, asset_id: str, asset_type: int, content: AssetContent) -> None:
        """Store what an asset's payload holds in place of its type, which its listing then shows."""
        try:
            self._set_content_locked(asset_id, asset_type, content)
        except RuntimeError as exc:
            log_buffer.log('Scraper', f'Failed to store the content of {asset_id}: {exc}')

    def _set_content_locked(self, asset_id: str, asset_type: int, content: AssetContent) -> None:
        type_name = content.type_name or self.get_asset_type_name(asset_type)
        with self._lock:
            entry = self.index['assets'].get(f'{asset_type}_{asset_id}')
            if entry is not None:
                entry['content'] = content.value
                entry['type_name'] = type_name
                self._schedule_index_commit()

    def get_content(self, asset_id: str, asset_type: int) -> AssetContent | None:
        """What the cache index says an asset's payload holds in place of its type, or None."""
        entry = self.index['assets'].get(f'{asset_type}_{asset_id}')
        return None if entry is None else entry_content(entry)

    def get_type_name_for_asset(
        self, asset_id: str, asset_type: int, *, probe_payload: bool = True
    ) -> str:
        """The name an asset is listed and exported under: what its payload holds, or its type's."""
        content = self.get_content(asset_id, asset_type)

        # Roblox metadata can disagree with the CDN payload type (for example,
        # RenderMesh bytes reported as Image and legacy PNG textures reported
        # as Mesh). Heal persisted entries lazily without requiring a re-download
        if content is None and probe_payload:
            content = self.probe_content(asset_id, asset_type)
            if content is not None:
                self.set_content(asset_id, asset_type, content)

        type_name = None if content is None else content.type_name
        return type_name or self.get_asset_type_name(asset_type)

    def list_assets(self, asset_types: set[int | str] | None = None) -> list[AssetEntry]:
        """
        List all cached assets, optionally filtered by types.

        Args:
            asset_types: Optional set of asset type IDs to filter by

        Returns:
            List of asset metadata dictionaries, named for what their payloads hold
        """
        # Take a snapshot to avoid dictionary changed during iteration
        assets = list(dict(self.index['assets']).values())

        if asset_types is not None and len(asset_types) > 0:
            int_filters = {t for t in asset_types if isinstance(t, int)}
            str_filters = {t for t in asset_types if isinstance(t, str)}

            def _matches(a: AssetEntry) -> bool:
                if int_filters and a['type'] in int_filters:
                    return True
                content = entry_content(a)
                return bool(
                    str_filters and content is not None and content.type_name in str_filters
                )

            assets = [a for a in assets if _matches(a)]

        # A payload's content names the listing, as it does on disk
        for asset in assets:
            content = entry_content(asset)
            if content is not None and content.type_name is not None:
                asset['type_name'] = content.type_name

        # Sort by cached_at descending (newest first)
        assets.sort(key=lambda a: a.get('cached_at', ''), reverse=True)

        return assets

    def get_available_export_formats_for_asset(
        self, asset_id: str, asset_type: int
    ) -> list[ExportFormat]:
        """The formats an asset can be exported as, in menu order: its conversions, then its bytes.

        They are remembered until the cache stores the asset again.
        """
        entry = self.get_asset_info(asset_id, asset_type)
        version = (asset_id, asset_type, entry['hash'] if entry is not None else '')
        formats = self._export_formats.get(version)
        if formats is None:
            formats = self._find_export_formats(asset_id, asset_type)
            if entry is not None:
                self._export_formats[version] = formats
        return in_menu_order(set(formats))

    def _find_export_formats(self, asset_id: str, asset_type: int) -> frozenset[ExportFormat]:
        """The formats an asset can be exported as, from its file, of which only the start is read."""
        formats = {ExportFormat.BIN, ExportFormat.RAW}
        path = self.get_asset_path(asset_id, asset_type)
        if not path.is_file() or not path.stat().st_size:
            return frozenset(formats)

        kind = classify(path)
        content = content_of(asset_type, kind)
        formats.update(CONVERSIONS.get(content, ()))
        formats.update(document_formats(document_kind(asset_type, kind)))
        if content is AssetContent.MESH and mesh.is_rigged(path):
            formats.add(ExportFormat.RIGGED_GLB)
        return frozenset(formats)

    def _export_job(
        self,
        asset_id: str,
        asset_type: int,
        data: bytes,
        resolved_name: str | None,
        folder: str,
    ) -> _ExportJob:
        """Where an asset exports to: a folder per format and type, and a name from the naming options."""
        type_name = self.get_type_name_for_asset(asset_id, asset_type)
        directory = self.export_dir / folder / type_name
        directory.mkdir(parents=True, exist_ok=True)

        asset_info = self.get_asset_info(asset_id, asset_type)
        hash_val = asset_info.get('hash', '') if asset_info else ''
        filename_parts: list[str] = []
        if self.app_config:
            naming_options = self.app_config.export_naming
            if 'name' in naming_options and resolved_name:
                sanitized_name = ''.join(
                    char if char.isalnum() or char in {' ', '-', '_'} else '_'
                    for char in resolved_name
                )
                filename_parts.append(sanitized_name[:100])
            if 'id' in naming_options and asset_id:
                filename_parts.append(asset_id)
            if 'hash' in naming_options and hash_val:
                filename_parts.append(hash_val)
        if not filename_parts:
            filename_parts.append(asset_id or hash_val)
        return _ExportJob(
            data=data,
            asset_id=asset_id,
            asset_type=asset_type,
            kind=classify(data),
            directory=directory,
            filename='_'.join(filename_parts)[:200],
        )

    # Exporters, one per format

    def _export_raw(self, job: _ExportJob) -> Path | None:
        return job.write('.bin', job.data)

    def _export_bin(self, job: _ExportJob) -> Path | None:
        # A TexturePack's decompressed bytes are its slot KTX2, kept beside the XML
        raw_data = (
            self.get_raw_asset(job.asset_id, job.asset_type)
            if job.asset_type == AssetType.TexturePack
            else None
        )
        if raw_data is not None:
            return job.write('.ktx2', raw_data)
        return job.write(self._detect_extension(job.data, job.asset_type), job.data)

    def _export_document(self, job: _ExportJob, kind: AssetKind) -> Path | None:
        return job.write(kind.extension, convert_document(job.data, job.asset_type, job.kind, kind))

    def _export_rigged_glb(self, job: _ExportJob) -> Path | None:
        result = job.path('.glb')
        mesh.export_glb(job.data, out=result)
        return result

    def _export_obj(self, job: _ExportJob) -> Path | None:
        result = job.path('.obj')
        if not mesh.is_mesh(job.data):
            csg.visual_mesh(rbx.Document.read(job.data)).to_obj(out=result)
            return result
        try:
            mesh.to_obj(job.data, out=result)
        except (mesh.MeshError, OSError) as exc:
            # The mesh itself, unconverted, is still worth having
            if job.strict:
                raise
            log_buffer.log('Export', f'Failed to convert mesh to OBJ: {exc}')
            return job.write('.mesh', job.data)
        return result

    def _export_solid_model_rbxmx(self, job: _ExportJob) -> Path | None:
        # The operations inside, with missing geometry filled, or else the model itself
        document = rbx.Document.read(job.data)
        parts = csg.child_document(document, fill_missing=True)
        result = job.path('.rbxmx')
        (parts if parts is not None else document).to_rbxmx(out=result)
        return result

    def _export_animation(self, job: _ExportJob, *, curves: bool) -> Path | None:
        result = job.path('.rbxmx')
        convert = animation.to_curves if curves else animation.to_keyframes
        convert(job.data, out=result)
        return result

    def _export_png(self, job: _ExportJob) -> Path | None:
        result = job.path('.png')
        try:
            texture.image_to_png(job.data, out=result)
        except texture.TextureError as exc:
            # A picture this can't decode is still worth having as it is
            if job.strict:
                raise
            log_buffer.log('Export', f'Failed to convert image to PNG: {exc}')
            return job.write(job.kind.extension or '.bin', job.data)
        return result

    def _export_audio(self, job: _ExportJob) -> Path | None:
        extension = job.kind.extension if job.kind.is_audio else '.ogg'
        return job.write(extension, job.data)

    def _export_texture_pack_xml(self, job: _ExportJob) -> Path | None:
        result = job.path('.xml')
        compression.unwrap(job.data, out=result)
        return result

    def _export_texture_pack_images(self, job: _ExportJob) -> Path | None:
        return self._export_texturepack(job.data, job.asset_id, job.directory, job.filename)

    def _export_json(self, job: _ExportJob) -> Path | None:
        return job.write('.json', job.data)

    def _export_font(self, job: _ExportJob) -> Path | None:
        return job.write(self._detect_extension(job.data, job.asset_type), job.data)

    def _exporter(self, export_format: ExportFormat) -> Callable[[_ExportJob], Path | None] | None:
        """The exporter that writes a format, or None for those the cache viewer writes itself."""
        document_kind = export_format.document_kind
        if document_kind is not None and not export_format.name.startswith('MODIFIED_'):
            return lambda job: self._export_document(job, document_kind)
        exporters: dict[ExportFormat, Callable[[_ExportJob], Path | None]] = {
            ExportFormat.RAW: self._export_raw,
            ExportFormat.BIN: self._export_bin,
            ExportFormat.RIGGED_GLB: self._export_rigged_glb,
            ExportFormat.OBJ: self._export_obj,
            ExportFormat.SOLID_MODEL_RBXMX: self._export_solid_model_rbxmx,
            ExportFormat.KEYFRAMES_RBXMX: lambda job: self._export_animation(job, curves=False),
            ExportFormat.CURVES_RBXMX: lambda job: self._export_animation(job, curves=True),
            ExportFormat.PNG: self._export_png,
            ExportFormat.AUDIO: self._export_audio,
            ExportFormat.TEXTURE_PACK_XML: self._export_texture_pack_xml,
            ExportFormat.TEXTURE_PACK_IMAGES: self._export_texture_pack_images,
            ExportFormat.JSON: self._export_json,
            ExportFormat.FONT: self._export_font,
        }
        return exporters.get(export_format)

    @staticmethod
    def _default_format(asset_type: int, kind: AssetKind) -> ExportFormat | None:
        """What exporting without a format writes: a document as its own kind, a TexturePack as XML."""
        effective = document_kind(asset_type, kind)
        if effective is not kind:
            return ExportFormat.DOCUMENT_RBXL
        document_format = ExportFormat.for_document(effective)
        if document_format is not None:
            return document_format
        if content_of(asset_type, kind) is AssetContent.TEXTURE_PACK:
            return ExportFormat.TEXTURE_PACK_XML
        return None

    def _export_asset_impl(
        self,
        asset_id: str,
        asset_type: int,
        output_path: Path | None,
        resolved_name: str | None,
        export_format: ExportFormat | None,
    ) -> Path | None:
        data = self.get_asset(asset_id, asset_type)
        if not data:
            return None
        if output_path is not None:
            output_path.write_bytes(data)
            return output_path

        # Without a format, anything that has no default is written as it is
        if export_format is None:
            export_format = self._default_format(asset_type, classify(data))
            if export_format is None:
                return self._export_job(
                    asset_id, asset_type, data, resolved_name, 'converted'
                ).write('.bin', data)

        exporter = self._exporter(export_format)
        if exporter is None:
            msg = f'{export_format.name} is exported by the cache viewer'
            raise ValueError(msg)
        job = self._export_job(asset_id, asset_type, data, resolved_name, export_format.folder)
        return exporter(job)

    def export_asset(
        self,
        asset_id: str,
        asset_type: int,
        output_path: Path | None = None,
        resolved_name: str | None = None,
        export_format: ExportFormat | None = None,
    ) -> Path | None:
        """Export an asset to the exports folder, or to `output_path` as it is.

        Parameters
        ----------
        asset_id
            The asset's ID.
        asset_type
            The asset's Roblox type ID.
        output_path
            Write the payload here unconverted, instead of into the exports folder.
        resolved_name
            The asset's name, for the file name.
        export_format
            How to export it. Without one, a document is written in its own
            kind, a TexturePack as XML and anything else as it is.

        Returns
        -------
        Path | None
            The file written, or None on failure.
        """
        return _export_boundary(
            lambda: self._export_asset_impl(
                asset_id,
                asset_type,
                output_path,
                resolved_name,
                export_format,
            ),
            category='Scraper',
            message=f'Failed to export asset {asset_id}',
            fallback=None,
        )

    def convert_asset(
        self,
        asset_id: str,
        asset_type: int,
        export_format: ExportFormat,
        directory: Path,
        name: str,
    ) -> Path | None:
        """Write an asset in a format into a folder, under a name and the format's extension.

        Unlike `export_asset`, a failed conversion raises its error.

        Returns
        -------
        Path | None
            The file written, or None if the cache no longer holds the asset.
        """
        data = self.get_asset(asset_id, asset_type)
        if not data:
            return None
        exporter = self._exporter(export_format)
        if exporter is None:
            msg = f'{export_format.name} is exported by the cache viewer'
            raise ValueError(msg)
        job = _ExportJob(
            data=data,
            asset_id=asset_id,
            asset_type=asset_type,
            kind=classify(data),
            directory=directory,
            filename=name,
            strict=True,
        )
        return exporter(job)

    @staticmethod
    def _detect_extension(data: bytes, asset_type: int) -> str:
        """Pick a file extension for raw bytes from their kind and the asset type."""
        extension = _FIXED_EXTENSIONS.get(asset_type)
        if extension is not None:
            return extension

        # The bytes are written as they are, so a compressed asset keeps its wrapper's extension
        kind = classify(data, unwrap=False)
        if asset_type == AssetType.FontFace and not kind.is_font:
            return '.ttf'
        return document_kind(asset_type, kind).extension

    def _fetch_texture_for_export(self, map_name: str, map_id: str) -> bytes | None:
        if self._cache_scraper is not None:
            extra: dict[str, str] = {}
            cookie = self._cache_scraper.get_roblosecurity()
            if cookie:
                extra['Cookie'] = f'.ROBLOSECURITY={cookie};'
            texture_data, _status = self._cache_scraper.fetch_asset_with_place_id_retry(
                map_id,
                extra_headers=extra or None,
            )
            return texture_data

        api_url = f'https://assetdelivery.roblox.com/v1/asset/?id={map_id}'
        headers = {'User-Agent': 'Roblox/WinInet'}
        with suppress(Exception):
            cookie = get_roblosecurity()
            if cookie:
                headers['Cookie'] = f'.ROBLOSECURITY={cookie};'
        response = requests.get(
            api_url,
            headers=headers,
            timeout=15,
            allow_redirects=True,
        )
        if response.status_code == 200 and response.content:
            log_buffer.log(
                'Export',
                f'Successfully fetched {map_name} texture {map_id}, size: {len(response.content)} bytes',
            )
            return response.content
        log_buffer.log(
            'Export',
            f'API returned status {response.status_code} for {map_name} texture {map_id}',
        )
        return None

    def _export_texturepack_impl(
        self,
        data: bytes,
        asset_id: str,
        export_type_dir: Path,
    ) -> Path | None:
        log_buffer.log('Export', f'Starting TexturePack export for {asset_id}')
        pack = texture.TexturePack.read(data)
        maps: dict[str, str] = {}
        for texture_map in texture.TextureMap:
            map_id = pack.asset_id(texture_map)
            if map_id is not None:
                maps[str(texture_map).capitalize()] = str(map_id)
        log_buffer.log('Export', f'Found {len(maps)} texture maps: {list(maps.keys())}')

        if not maps:
            log_buffer.log('Export', f'No texture maps found in texture pack {asset_id}')
            return None

        exported_count = 0
        for map_name, map_id in maps.items():
            type_dir = export_type_dir / map_name
            type_dir.mkdir(exist_ok=True)
            texture_data = self.get_asset(str(map_id), 1)
            texture_hash = ''
            if texture_data:
                log_buffer.log('Export', f'Found cached {map_name} texture {map_id}')
                texture_info = self.get_asset_info(str(map_id), 1)
                texture_hash = texture_info.get('hash', '') if texture_info else ''
            else:
                log_buffer.log('Export', f'Fetching {map_name} texture {map_id} from API')
                try:
                    texture_data = self._fetch_texture_for_export(map_name, str(map_id))
                except (RuntimeError, requests.RequestException) as exc:
                    log_buffer.log('Export', f'Failed to fetch texture {map_id}: {exc}')
                    continue
            if not texture_data:
                log_buffer.log('Export', f'No data for texture {map_id}')
                continue

            filename_parts: list[str] = [map_id]
            if texture_hash:
                filename_parts.append(texture_hash)
            texture_path = type_dir / f'{"_".join(filename_parts)}.png'
            try:
                texture_path.write_bytes(texture_data)
            except OSError as exc:
                log_buffer.log(
                    'Export', f'Failed to write {map_name} texture to {texture_path}: {exc}'
                )
                continue
            exported_count += 1
            log_buffer.log('Export', f'Saved {map_name} texture to {texture_path}')

        if exported_count > 0:
            log_buffer.log('Export', f'Exported {exported_count} textures from pack {asset_id}')
            return export_type_dir
        log_buffer.log('Export', f'No textures exported for pack {asset_id}')
        return None

    def _export_texturepack(
        self,
        data: bytes,
        asset_id: str,
        export_type_dir: Path,
        _base_filename: str,
    ) -> Path | None:
        """Export texture pack by extracting all textures to subfolders."""
        try:
            return self._export_texturepack_impl(data, asset_id, export_type_dir)
        except (
            EOFError,
            OSError,
            RuntimeError,
            SyntaxError,
            TypeError,
            ValueError,
            requests.RequestException,
        ) as exc:
            log_buffer.log('Export', f'Failed to export texture pack {asset_id}: {exc}')
            return None

    def _delete_asset_files(self, asset_id: str, asset_type: int) -> None:
        asset_path = self.get_asset_path(asset_id, asset_type)
        if asset_path.exists():
            asset_path.unlink()
        raw_path = self.get_raw_asset_path(asset_id, asset_type)
        if raw_path.exists():
            raw_path.unlink()
        if asset_type == AssetType.TexturePack:
            self.delete_texturepack_slot_files(asset_id)

    def _delete_asset_impl(self, asset_id: str, asset_type: int) -> None:
        self._delete_asset_files(asset_id, asset_type)
        with self._lock:
            asset_key = f'{asset_type}_{asset_id}'
            if asset_key in self.index['assets']:
                del self.index['assets'][asset_key]
                self._save_index()

    def delete_asset(self, asset_id: str, asset_type: int) -> bool:
        """
        Delete an asset from cache.

        Args:
            asset_id: Asset ID
            asset_type: Asset type ID

        Returns:
            True if deleted successfully
        """
        try:
            self._delete_asset_impl(asset_id, asset_type)
        except (OSError, RuntimeError) as exc:
            log_buffer.log('Scraper', f'Failed to delete asset {asset_id}: {exc}')
            return False
        else:
            return True

    def _delete_batch_asset_files(self, asset_id: str, asset_type: int) -> bool:
        try:
            self._delete_asset_files(asset_id, asset_type)
        except OSError as e:
            log_buffer.log('Scraper', f'Failed to delete asset file {asset_id}: {e}')
            return False
        else:
            return True

    def _commit_batch_delete(self, assets: list[tuple[str, int]], deleted_count: int) -> None:
        with self._lock:
            for asset_id, asset_type in assets:
                self.index['assets'].pop(f'{asset_type}_{asset_id}', None)
            if deleted_count > 0:
                self._save_index()

        with self._asset_cache_lock:
            for asset_id, asset_type in assets:
                self._asset_cache.pop(f'{asset_type}_{asset_id}', None)

    def delete_assets_batch(self, assets: list[tuple[str, int]]) -> tuple[int, int]:
        """
        Delete multiple assets efficiently by batching index writes.

        This is MUCH faster than calling delete_asset() multiple times because
        it only writes the index file ONCE instead of N times for N assets.

        Args:
            assets: List of (asset_id, asset_type) tuples to delete

        Returns:
            Tuple of (deleted_count, failed_count)
        """
        deleted_count = 0
        failed_count = 0

        try:
            for asset_id, asset_type in assets:
                if self._delete_batch_asset_files(asset_id, asset_type):
                    deleted_count += 1
                else:
                    failed_count += 1
            self._commit_batch_delete(assets, deleted_count)
        except RuntimeError as exc:
            log_buffer.log('Scraper', f'Batch delete failed: {exc}')
            return deleted_count, failed_count
        else:
            return deleted_count, failed_count

    def clear_cache(self, asset_type: int | None = None) -> int:
        """
        Clear cached assets.

        Args:
            asset_type: Optional asset type to clear, or None for all

        Returns:
            Number of assets deleted
        """
        count = 0
        assets_to_delete = [
            (asset_info['id'], asset_info['type'])
            for asset_info in self.index['assets'].values()
            if asset_type is None or asset_info['type'] == asset_type
        ]

        if assets_to_delete:
            count, _failed = self.delete_assets_batch(assets_to_delete)
        return count

    def get_cache_stats(self) -> CacheStats:
        """Get cache statistics."""
        # Take a snapshot to avoid dictionary changed during iteration
        assets_snapshot = dict(self.index['assets'])

        total_assets = len(assets_snapshot)
        total_size = sum(a.get('size', 0) for a in assets_snapshot.values())

        types_count: dict[str, int] = {}
        for asset_info in assets_snapshot.values():
            type_name = asset_info.get('type_name', 'Unknown')
            types_count[type_name] = types_count.get(type_name, 0) + 1

        return {
            'total_assets': total_assets,
            'total_size': total_size,
            'types_count': types_count,
        }
