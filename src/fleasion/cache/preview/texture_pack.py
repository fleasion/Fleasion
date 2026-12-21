"""Texture packs as a preview shows them: each map, the slot it fills, and where its image comes from."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Final

from fleasion.localization import tr
lazy from libfleasion import compression, texture

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True, slots=True)
class FetchedTexture:
    """A texture map's image, as a texture source delivers it."""

    data: bytes
    """The image, as Roblox delivers it."""

    hash: str = ''
    """The cache's hash of the image, or empty when it came from the network."""


type TextureSource = Callable[[str], FetchedTexture]
"""Fetches a texture map by its asset ID. Runs on a job's thread, and raises when the map can't be had."""


class RecentDownloads:
    """The maps downloaded for previews most recently, so going back to a pack is instant.

    They stay in memory only: stored in the cache, they would be listed as
    assets the scraper saw. Safe to use from several jobs at once.
    """

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._size = 0
        self._maps: OrderedDict[str, bytes] = OrderedDict()
        self._lock = Lock()

    def get(self, map_id: str, download: Callable[[], bytes]) -> bytes:
        """A map's image as last downloaded, or else downloaded now and remembered."""
        with self._lock:
            data = self._maps.get(map_id)
            if data is not None:
                self._maps.move_to_end(map_id)
                return data

        data = download()
        with self._lock:
            self._size += len(data) - len(self._maps.pop(map_id, b''))
            self._maps[map_id] = data
            while self._size > self._max_bytes:
                _, dropped = self._maps.popitem(last=False)
                self._size -= len(dropped)
        return data


recent_downloads: Final = RecentDownloads(64 * 1024 * 1024)
"""The maps every preview downloaded lately, whichever window it is in."""


@dataclass(frozen=True, slots=True)
class PackMap:
    """One map a texture pack names."""

    name: str
    """The map's name for its tag, such as Color or Normal."""

    map_id: str
    """The asset ID of the map's image."""

    slot: int
    """The slot the map fills."""

    slot_key: str
    """The pack's asset ID and the slot, as replace_ids takes a slot."""


@dataclass(frozen=True, slots=True)
class PackContents:
    """The maps a texture pack names, and its XML."""

    maps: tuple[PackMap, ...]
    """Each map that names an image, in the pack's order."""

    xml: str
    """The pack's XML, for copying."""


def _map_names() -> dict[str, str]:
    """The name to show for each map tag a texture pack can have."""
    return {
        'color': tr('cache.texture_map.color'),
        'albedo': tr('cache.texture_map.albedo'),
        'diffuse': tr('cache.texture_map.diffuse'),
        'basecolor': tr('cache.texture_map.basecolor'),
        'normal': tr('cache.texture_map.normal'),
        'normalmap': tr('cache.texture_map.normalmap'),
        'bumpmap': tr('cache.texture_map.bumpmap'),
        'metalness': tr('cache.texture_map.metalness'),
        'orm': tr('cache.texture_map.orm'),
        'roughness': tr('cache.texture_map.roughness'),
        'emissive': tr('cache.texture_map.emissive'),
        'emissivemap': tr('cache.texture_map.emissivemap'),
        'height': tr('cache.texture_map.height'),
        'heightmap': tr('cache.texture_map.heightmap'),
        'displacement': tr('cache.texture_map.displacement'),
    }


def read_pack(data: bytes, asset_id: str) -> PackContents:
    """The maps of a texture pack asset, named, with the slots they fill."""
    pack = texture.TexturePack.read(data)
    names = _map_names()
    maps = tuple(
        PackMap(
            names[entry.tag],
            str(entry.asset_id),
            entry.map.index,
            f'{asset_id}:{entry.map.index}',
        )
        for entry in pack.entries
        if entry.asset_id is not None
    )
    return PackContents(maps, compression.unwrap(data).decode('utf-8', errors='replace'))
