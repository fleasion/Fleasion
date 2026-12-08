"""Remember which assets each original CDN location delivers.

Roblox can download asset files straight from the CDN using URLs it did not get
from an asset-delivery lookup the proxy can see, for example during the bulk
preload when joining a game. CDN paths are content addressed and stay the same
across sessions, so a path learned once identifies its asset in later sessions
too, however the client came to know it.
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fleasion.utils import CONFIG_DIR, log_buffer
from fleasion.utils.json_types import JsonObject, as_json_object, as_object_dict, as_object_list

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

_FORMAT_VERSION = 1
_DEFAULT_LIMIT = 65536
_DEFAULT_SAVE_DELAY_SECONDS = 15.0
# Identical uploads share one content-addressed path
_ASSETS_PER_LOCATION = 8
# Seconds before a looked-up asset is looked up again. Files only change when
# the asset is updated, so a restart or client switch should not redo it
_RECHECK_SECONDS = 24 * 3600.0
# Request shapes kept per asset type or slot. A client can ask for one type in
# several ways, such as images at more than one quality, each a different file
_SHAPES_PER_TEMPLATE = 4


@dataclass(frozen=True, slots=True)
class LearnedAsset:
    """One asset, or TexturePack slot, that an original CDN location delivers."""

    asset_id: int
    map_index: int | None = None
    type_id: int | None = None


def location_key(url: str) -> str | None:
    """Return the query-free ``https://host/path`` key of a CDN URL.

    Signed query strings change on every lookup while the path stays fixed.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != 'https' or not parts.hostname or len(parts.path) <= 1:
        return None
    return f'https://{parts.hostname.lower()}{parts.path}'


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _decode_asset(raw: object) -> LearnedAsset | None:
    fields = as_object_list(raw)
    if fields is None or len(fields) != 3:
        return None
    asset_id = _optional_int(fields[0])
    if asset_id is None or asset_id <= 0:
        return None
    return LearnedAsset(asset_id, _optional_int(fields[1]), _optional_int(fields[2]))


class LearnedLocations:
    """Bounded, persistent map from original CDN locations to their assets.

    Parameters
    ----------
    path : Path or None
        JSON file to load from and save to. ``None`` keeps the index in memory.
    limit : int
        Most locations kept; the least recently learned are dropped first.
    save_delay : float
        Seconds to batch changes before writing them to disk.
    """

    def __init__(
        self,
        path: Path | None,
        *,
        limit: int = _DEFAULT_LIMIT,
        save_delay: float = _DEFAULT_SAVE_DELAY_SECONDS,
    ) -> None:
        self._path = path
        self._limit = limit
        self._save_delay = save_delay
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[LearnedAsset, ...]] = OrderedDict()
        # Template key -> the client's own V3 batch entries, without their IDs,
        # newest first
        self._v3_templates: dict[str, list[JsonObject]] = {}
        # Asset ID -> asset type, newest last
        self._types: dict[int, int] = {}
        # Asset ID -> wall-clock time Roblox last answered a lookup for it,
        # with its files or a refusal
        self._checked: dict[int, float] = {}
        self._loaded = path is None
        self._dirty = False
        self._timer: threading.Timer | None = None
        self._forget_listeners: set[Callable[[], None]] = set()

    def learn(self, url: str, asset: LearnedAsset) -> bool:
        """Record that ``url`` delivers ``asset``. Returns whether anything changed."""
        key = location_key(url)
        if key is None:
            return False
        with self._lock:
            self._load_locked()
            known = self._entries.get(key, ())
            if known and known[0] == asset:
                return False
            others = tuple(entry for entry in known if entry != asset)
            self._entries[key] = (asset, *others)[:_ASSETS_PER_LOCATION]
            self._entries.move_to_end(key)
            while len(self._entries) > self._limit:
                self._entries.popitem(last=False)
            if asset.type_id is not None:
                self._remember_type_locked(asset.asset_id, asset.type_id)
            self._dirty = True
            self._schedule_save_locked()
        return True

    def lookup(self, url: str) -> tuple[LearnedAsset, ...]:
        """Return the assets known to be delivered by ``url``, newest first."""
        key = location_key(url)
        if key is None:
            return ()
        with self._lock:
            self._load_locked()
            return self._entries.get(key, ())

    def asset_types(self, asset_ids: Iterable[int]) -> dict[int, int]:
        """Return the learned asset type of each given asset ID that has one."""
        with self._lock:
            self._load_locked()
            return {
                asset_id: type_id
                for asset_id in asset_ids
                if (type_id := self._types.get(asset_id)) is not None
            }

    def remember_type(self, asset_id: int, type_id: int) -> None:
        """Record an asset's type without a location, as for TexturePack manifests."""
        with self._lock:
            self._load_locked()
            if self._types.get(asset_id) != type_id:
                self._remember_type_locked(asset_id, type_id)
                self._dirty = True
                self._schedule_save_locked()

    def mark_checked(self, asset_ids: Iterable[int]) -> None:
        """Record that Roblox just answered a lookup for these assets."""
        now = time.time()
        with self._lock:
            self._load_locked()
            for asset_id in asset_ids:
                self._checked.pop(asset_id, None)
                self._checked[asset_id] = now
            while len(self._checked) > self._limit:
                del self._checked[next(iter(self._checked))]
            self._dirty = True
            self._schedule_save_locked()

    def due(self, asset_ids: Iterable[int]) -> set[int]:
        """Return the given asset IDs not looked up within the recheck window."""
        cutoff = time.time() - _RECHECK_SECONDS
        with self._lock:
            self._load_locked()
            return {
                asset_id for asset_id in asset_ids if self._checked.get(asset_id, cutoff) <= cutoff
            }

    def remember_v3_template(self, key: str, template: JsonObject) -> bool:
        """Keep one way the client asks for an asset type or slot.

        Returns whether the shape is new. Alternating between shapes already
        kept is not a change.
        """
        with self._lock:
            self._load_locked()
            shapes = self._v3_templates.setdefault(key, [])
            if template in shapes:
                return False
            shapes.insert(0, template)
            del shapes[_SHAPES_PER_TEMPLATE:]
            self._dirty = True
            self._schedule_save_locked()
        return True

    def v3_templates(self) -> dict[str, list[JsonObject]]:
        """Return the client's V3 batch entry shapes for each asset type or slot seen."""
        with self._lock:
            self._load_locked()
            return {key: list(shapes) for key, shapes in self._v3_templates.items()}

    def forget_locations(self) -> int:
        """Drop every learned location, asset type and lookup time, and save now.

        The client's request shapes are kept, so the client's own files can be
        learned again without waiting for it to ask. Returns how many locations
        were dropped.
        """
        with self._lock:
            self._load_locked()
            forgotten = len(self._entries)
            self._entries.clear()
            self._types.clear()
            self._checked.clear()
            self._dirty = True
            listeners = tuple(self._forget_listeners)
        self.flush()
        for listener in listeners:
            listener()
        return forgotten

    def subscribe_forgotten(self, listener: Callable[[], None]) -> None:
        """Call ``listener`` after :meth:`forget_locations` clears the index."""
        with self._lock:
            self._forget_listeners.add(listener)

    def unsubscribe_forgotten(self, listener: Callable[[], None]) -> None:
        """Stop notifying a retired consumer."""
        with self._lock:
            self._forget_listeners.discard(listener)

    def __len__(self) -> int:
        with self._lock:
            self._load_locked()
            return len(self._entries)

    def flush(self) -> None:
        """Write pending changes now."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if not self._dirty or self._path is None:
                return
            payload: JsonObject = {
                'version': _FORMAT_VERSION,
                'locations': {
                    key: [[a.asset_id, a.map_index, a.type_id] for a in assets]
                    for key, assets in self._entries.items()
                },
                'v3_templates': {key: [*shapes] for key, shapes in self._v3_templates.items()},
                'types': {str(asset_id): type_id for asset_id, type_id in self._types.items()},
                'checked': {
                    str(asset_id): checked_at for asset_id, checked_at in self._checked.items()
                },
            }
            self._dirty = False
        self._write(payload)

    def _remember_type_locked(self, asset_id: int, type_id: int) -> None:
        self._types.pop(asset_id, None)
        self._types[asset_id] = type_id
        while len(self._types) > self._limit:
            del self._types[next(iter(self._types))]

    def _schedule_save_locked(self) -> None:
        if self._path is None or self._timer is not None:
            return
        timer = threading.Timer(self._save_delay, self.flush)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _write(self, data: JsonObject) -> None:
        path = self._path
        if path is None:
            return
        payload = json.dumps(data, separators=(',', ':'))
        temporary = path.with_name(f'{path.name}.tmp')
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(payload, encoding='utf-8')
            temporary.replace(path)
        except OSError as exc:
            log_buffer.log('Replacer', f'Could not save learned CDN locations: {exc}')
            with self._lock:
                self._dirty = True

    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        path = self._path
        if path is None:
            return
        try:
            data = as_object_dict(json.loads(path.read_text(encoding='utf-8')))
        except FileNotFoundError:
            return
        except OSError, ValueError:
            log_buffer.log('Replacer', 'Ignoring unreadable learned CDN locations')
            return
        if data is None or data.get('version') != _FORMAT_VERSION:
            return
        for key, raw_shapes in (as_object_dict(data.get('v3_templates')) or {}).items():
            # Older files kept a single shape per key
            listed = as_object_list(raw_shapes)
            candidates = listed if listed is not None else [raw_shapes]
            shapes = [shape for raw in candidates if (shape := as_json_object(raw)) is not None]
            if shapes:
                self._v3_templates[key] = shapes[:_SHAPES_PER_TEMPLATE]
        for key, raw in (as_object_dict(data.get('locations')) or {}).items():
            raw_assets = as_object_list(raw)
            if raw_assets is None or location_key(key) != key:
                continue
            assets = tuple(asset for asset in map(_decode_asset, raw_assets) if asset is not None)
            if not assets:
                continue
            self._entries[key] = assets[:_ASSETS_PER_LOCATION]
            # Files saved before types were stored still carry them per location
            for asset in assets:
                if asset.type_id is not None:
                    self._types.setdefault(asset.asset_id, asset.type_id)
        while len(self._entries) > self._limit:
            self._entries.popitem(last=False)
        for raw_id, raw_type in (as_object_dict(data.get('types')) or {}).items():
            type_id = _optional_int(raw_type)
            if raw_id.isdigit() and type_id is not None:
                self._remember_type_locked(int(raw_id), type_id)
        # Older files kept refused assets apart; a refusal is also a lookup
        for field in ('unavailable', 'checked'):
            for raw_id, raw_time in (as_object_dict(data.get(field)) or {}).items():
                if (
                    raw_id.isdigit()
                    and isinstance(raw_time, int | float)
                    and not isinstance(raw_time, bool)
                ):
                    self._checked[int(raw_id)] = float(raw_time)


@cache
def shared_learned_locations() -> LearnedLocations:
    """Return the process-wide index saved in the config folder.

    It outlives proxy restarts and automatic Roblox cache clears, because CDN
    paths stay valid across sessions.
    """
    return LearnedLocations(CONFIG_DIR / 'asset_locations.json')
