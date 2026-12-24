"""Exporting cached assets to files, named for what Roblox calls them where the cache knows.

Everything here writes files and returns where they went, or raises; the
cache viewer asks where to write and tells the user what was written.
"""

from __future__ import annotations

import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from PySide6.QtCore import QProcess
lazy from libfleasion.animation import Rig
lazy from libfleasion.asset import classify

from fleasion.cache.export_formats import ExportFormat, copy_format
from fleasion.cache.records import safe_filename
from fleasion.localization import tr
from fleasion.utils import log_buffer, open_folder
from fleasion.utils.roblox.asset_types import AssetType
lazy from libfleasion import animation

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

    from libfleasion.rbx import Document

    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.records import AssetRecord

MODIFIED_FORMATS: Final = frozenset({ExportFormat.MODIFIED_RBXM, ExportFormat.MODIFIED_RBXMX})
"""The formats that write a document as edited in the structure viewer."""

_FALLBACK_FORMATS: Final = frozenset({ExportFormat.BIN, ExportFormat.RAW})
"""The formats every asset can be exported in."""

_FORMAT_READERS: Final = 4
"""How many files are read at once to find the formats a selection shares."""

_FORMAT_BATCH: Final = 256
"""How many assets are checked before asking whether any format is left to rule out."""

_TEXTURE_SLOTS: Final = {0: 'Color', 1: 'Normal', 2: 'ORM'}
"""The slots a texture pack's captured KTX2 files are kept for, by slot number."""

_MODIFIED_SUFFIX: Final = '_MODIFIED'
"""The suffix an edited document's export carries, so it never replaces the original."""

type GameDump = dict[str, dict[str, int]]
"""Asset IDs by name, grouped by type name, as the PreJsons browser imports a custom dump."""

type SlotFile = tuple[Path, str]
"""A captured texture pack slot file, and the name its export takes."""


def other_rig(rig: Rig) -> Rig:
    """The rig to retarget an animation of a rig to: R6 for R15, otherwise R15."""
    return Rig.R6 if rig is Rig.R15 else Rig.R15


def write_game_dump(dump: GameDump, path: Path) -> int:
    """Write a game dump as JSON, and count the assets it names."""
    path.write_text(json.dumps(dump, indent=2), encoding='utf-8')
    total = sum(len(names) for names in dump.values())
    log_buffer.log('Scraper', f'Exported game dump ({total} assets) to {path}')
    return total


def copy_slot_files(files: Sequence[SlotFile], directory: Path) -> list[Path]:
    """Copy captured slot files into a folder under their export names, and list the copies."""
    copies: list[Path] = []
    for source, name in files:
        copy = directory / name
        shutil.copy2(source, copy)
        copies.append(copy)
    return copies


def _reveal(target: Path, *, select_file: bool, export_dir: Path) -> None:
    """Open an export in the file manager, selecting the file in Explorer when there is one."""
    if select_file:
        if target.is_file():
            explorer = shutil.which('explorer.exe')
            if explorer is not None:
                started, _pid = QProcess.startDetached(
                    explorer, ['/select,', str(target.resolve())]
                )
                if started:
                    return
        open_folder(target.parent)
        return
    open_folder(target if target.is_dir() else export_dir)


class Exports:
    """Exports of assets from a cache, named by the names Roblox gives them."""

    def __init__(
        self, cache_manager: CacheManager, resolved_name: Callable[[str], str | None]
    ) -> None:
        self._cache = cache_manager
        self._resolved_name = resolved_name

    @property
    def directory(self) -> Path:
        """The folder exports go to unless the user picks another."""
        return self._cache.export_dir

    def _file_name(self, asset_id: str) -> str | None:
        """An asset's resolved name, safe as a file name, or None without one."""
        name = self._resolved_name(asset_id)
        return safe_filename(name) if name else None

    # What can be exported

    def formats(self, assets: Sequence[AssetRecord], *, edited: bool) -> frozenset[ExportFormat]:
        """The formats every one of some assets can be exported in.

        An edited document, when it is the only asset, can also be exported
        as edited.
        """
        formats: set[ExportFormat] | None = None
        with ThreadPoolExecutor(max_workers=_FORMAT_READERS) as readers:
            for batch in batched(assets, _FORMAT_BATCH, strict=False):
                for available in readers.map(self._formats_of, batch):
                    formats = set(available) if formats is None else formats & set(available)

                # A mixed selection soon has nothing more to rule out
                if formats is not None and formats <= _FALLBACK_FORMATS:
                    break
        if not formats:
            return _FALLBACK_FORMATS
        if edited and len(assets) == 1 and ExportFormat.DOCUMENT_RBXM in formats:
            formats |= MODIFIED_FORMATS
        return frozenset(formats)

    def _formats_of(self, asset: AssetRecord) -> list[ExportFormat]:
        return self._cache.get_available_export_formats_for_asset(asset['id'], asset['type'])

    # Writing exports

    def export_to(self, asset: AssetRecord, path: Path) -> Path | None:
        """Export an asset as it is cached to a file, and say where it went, or None on failure."""
        written = self._cache.export_asset(
            asset['id'], asset['type'], path, resolved_name=self._file_name(asset['id'])
        )
        if written:
            log_buffer.log('Scraper', f'Exported asset {asset["id"]} to {written}')
        return written

    def export_many(
        self,
        assets: Sequence[AssetRecord],
        export_format: ExportFormat | None = None,
        *,
        on_exported: Callable[[int], None],
        stopped: Callable[[], bool],
    ) -> list[Path]:
        """Export assets to the export folder.

        Parameters
        ----------
        assets
            The assets, which can take minutes to export when there are thousands.
        export_format
            The format of each file, or None for each asset's own.
        on_exported
            Called after each asset with how many are done.
        stopped
            Asked before each asset whether to leave out the rest.

        Returns
        -------
        list[Path]
            The files written.
        """
        paths: list[Path] = []
        for done, asset in enumerate(assets, start=1):
            if stopped():
                break
            path = self._cache.export_asset(
                asset['id'],
                asset['type'],
                resolved_name=self._file_name(asset['id']),
                export_format=export_format,
            )
            if path:
                paths.append(path)
            on_exported(done)
        label = export_format.name if export_format is not None else 'their own formats'
        log_buffer.log('Scraper', f'Exported {len(paths)}/{len(assets)} assets as {label}')
        return paths

    def copy_file(self, asset: AssetRecord, directory: Path) -> Path | None:
        """Write an asset into a folder for the clipboard, in the format other apps open.

        Named for the asset's resolved name, or its ID. Raises when the cache
        no longer holds the asset or the conversion fails.

        Returns
        -------
        Path | None
            The file, or None if the asset holds nothing to copy, such as JSON.
        """
        data = self._cache.get_asset(asset['id'], asset['type'])
        if not data:
            raise FileNotFoundError(
                tr('ui.cache.cache_viewer.failed_to_load_asset_value', value0=asset['id'])
            )
        export_format = copy_format(asset['type'], classify(data))
        if export_format is None:
            return None
        name = self._file_name(asset['id']) or asset['id']
        return self._cache.convert_asset(asset['id'], asset['type'], export_format, directory, name)

    def game_dump(self, named_assets: Sequence[tuple[str, AssetRecord]]) -> GameDump:
        """Assets' IDs by name, grouped by type and sorted by type name.

        A repeated name is numbered, so no asset is lost.
        """
        by_type: GameDump = {}
        repeats: dict[tuple[str, str], int] = {}
        for name, asset in named_assets:
            raw_id = asset.get('id') or asset.get('asset_id')
            try:
                asset_id = int(cast('str | int', raw_id))
            except TypeError, ValueError:
                continue
            type_name = self._cache.get_type_name_for_asset(str(asset_id), asset['type'])
            bucket = by_type.setdefault(type_name, {})
            key = name
            if key in bucket:
                repeats[type_name, name] = repeats.get((type_name, name), 1) + 1
                key = f'{name} ({repeats[type_name, name]})'
            bucket[key] = asset_id
        return {type_name: by_type[type_name] for type_name in sorted(by_type)}

    def slot_files(self, asset_id: str) -> list[SlotFile]:
        """A texture pack's captured per-slot KTX2s, and every Roblox mip pack captured for them."""
        slot_dir = self._cache.get_texturepack_slot_dir()
        found: list[SlotFile] = []
        for slot, name in _TEXTURE_SLOTS.items():
            source = slot_dir / f'{asset_id}_slot{slot}.ktx2'
            if source.exists():
                found.append((source, f'{asset_id}_slot{slot}_{name}.ktx2'))
            for pack in self._cache.get_texturepack_slot_pack_paths(asset_id, slot):
                pack_suffix = pack.name.split(f'{asset_id}_slot{slot}_', 1)[-1]
                found.append((pack, f'{asset_id}_slot{slot}_{name}_{pack_suffix}'))
        return found

    @staticmethod
    def texture_packs(assets: Collection[AssetRecord]) -> list[str]:
        """The IDs of the texture packs among some assets."""
        return [str(asset['id']) for asset in assets if asset.get('type') == AssetType.TexturePack]

    def write_modified(
        self, asset: AssetRecord, export_format: ExportFormat, document: Document
    ) -> Path:
        """Write a document as edited, beside the asset's other exports. Raises on failure."""
        asset_id = str(asset.get('id', ''))
        type_name = self._cache.get_asset_type_name(asset['type'])
        directory = self._cache.export_dir / export_format.folder / type_name
        directory.mkdir(parents=True, exist_ok=True)
        base = f'{self._file_name(asset_id) or asset_id}{_MODIFIED_SUFFIX}'
        if export_format is ExportFormat.MODIFIED_RBXM:
            path = directory / f'{base}.rbxm'
            path.write_bytes(document.to_rbxm())
        else:
            path = directory / f'{base}.rbxmx'
            path.write_bytes(document.to_rbxmx())
        log_buffer.log('Scraper', f'Exported modified RBXM/RBXMX to {path}')
        return path

    def retarget(self, asset: AssetRecord, target: Rig, out: Path) -> None:
        """Retarget a cached animation to another rig, written to a file.

        Raises
        ------
        FileNotFoundError
            If the cache no longer holds the animation.
        animation.AnimationError
            If the animation can't be retargeted.
        """
        source = self._cache.get_asset_path(asset['id'], asset['type'])
        if not source.exists():
            raise FileNotFoundError(source)
        animation.convert_rig(source, target, out=out)

    # Showing exports

    def location(self, paths: Sequence[Path]) -> tuple[Path, bool]:
        """Where to show some exports, and whether it is a file: the one file, or the folder they share."""
        existing = [path for path in paths if path.exists()]
        if not existing:
            return self._cache.export_dir, False
        if len(existing) == 1:
            return existing[0], existing[0].is_file()
        folders = [path if path.is_dir() else path.parent for path in existing]
        if all(folder == folders[0] for folder in folders):
            return folders[0], False
        return Path(os.path.commonpath([str(folder) for folder in folders])), False

    def reveal(self, paths: Sequence[Path]) -> None:
        """Open exports in the file manager, falling back to their folder, then the export folder."""
        target, select_file = self.location(paths)
        export_dir = self._cache.export_dir
        try:
            _reveal(target, select_file=select_file, export_dir=export_dir)
        except (OSError, RuntimeError) as exc:
            log_buffer.log('Export', f'Could not open export target {target}: {exc}')
            fallback = target.parent if select_file else target if target.is_dir() else export_dir
            try:
                open_folder(fallback)
            except (OSError, RuntimeError) as fallback_exc:
                log_buffer.log('Export', f'Fallback open failed for {target}: {fallback_exc}')
