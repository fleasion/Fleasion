"""Exporting cached assets to files, with the dialogs that ask where and tell what was written."""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from fleasion.cache.export_formats import ExportFormat
from fleasion.localization import tr, tr_count
from fleasion.utils import log_buffer, open_folder
from fleasion.utils.roblox.asset_types import AssetType
lazy from libfleasion import animation

from .records import open_export_path, safe_filename

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from libfleasion.animation import Rig

    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.preview.rbxm_preview import PreviewDocument, RbxmPreviewWidget

    from .records import AssetRecord

# The slots a texture pack's captured KTX2 files are kept for, by slot number
_TEXTURE_SLOTS = {0: 'Color', 1: 'Normal', 2: 'ORM'}

# The suffix an edited document's export carries, so it never replaces the original
_MODIFIED_SUFFIX = '_MODIFIED'


class Exporter(QObject):
    """Exports assets from the cache, named for what Roblox calls them where it knows."""

    _warning = Signal(str, str)
    """A warning's title and text, sent from a conversion thread to show on the GUI thread."""

    def __init__(
        self,
        parent: QWidget,
        cache_manager: CacheManager,
        resolved_name: Callable[[str], str | None],
    ) -> None:
        super().__init__(parent)
        self._parent = parent
        self._cache = cache_manager
        self._resolved_name = resolved_name
        self._warning.connect(self._show_warning)

    def _file_name(self, asset_id: str) -> str | None:
        """An asset's resolved name, safe as a file name, or None without one."""
        name = self._resolved_name(asset_id)
        return safe_filename(name) if name else None

    # Exports

    def export_one(self, asset: AssetRecord) -> None:
        """Export an asset as it is cached, to a file the user picks."""
        file_path, _ = QFileDialog.getSaveFileName(
            self._parent,
            tr('ui.cache.cache_viewer.export_asset'),
            f'{asset["id"]}.bin',
            tr('ui.cache.cache_viewer.all_files'),
        )
        if not file_path:
            return
        path = self._cache.export_asset(
            asset['id'], asset['type'], Path(file_path), resolved_name=self._file_name(asset['id'])
        )
        if not path:
            QMessageBox.critical(
                self._parent,
                tr('ui.cache.cache_viewer.error'),
                tr('ui.cache.cache_viewer.failed_to_export_asset'),
            )
            return
        log_buffer.log('Scraper', f'Exported asset {asset["id"]} to {path}')
        self.show_complete(
            tr('cache.export.success_title'),
            tr('cache.export.asset_exported_to', path=path),
            [path],
        )

    def export_many(
        self, assets: Sequence[AssetRecord], export_format: ExportFormat | None = None
    ) -> list[Path]:
        """Export assets to the export folder, as a format or as their own, and list the files written."""
        paths: list[Path] = []
        for asset in assets:
            path = self._cache.export_asset(
                asset['id'],
                asset['type'],
                resolved_name=self._file_name(asset['id']),
                export_format=export_format,
            )
            if path:
                paths.append(path)
        label = export_format.name if export_format is not None else 'their own formats'
        log_buffer.log('Scraper', f'Exported {len(paths)}/{len(assets)} assets as {label}')
        return paths

    def export_as(self, assets: Sequence[AssetRecord], export_format: ExportFormat) -> None:
        """Export the selected assets in a format, and say where they went."""
        if not assets:
            QMessageBox.warning(
                self._parent,
                tr('ui.cache.cache_viewer.no_selection'),
                tr('ui.cache.cache_viewer.please_select_assets_to_export'),
            )
            return
        paths = self.export_many(assets, export_format)
        location = self.open_target(paths)[0]
        self.show_complete(
            tr('cache.export.complete_title'),
            tr(
                'cache.export.one_asset_as_format'
                if len(paths) == 1
                else 'cache.export.assets_as_format',
                count=len(paths),
                export_format=export_format.label,
                location=location,
            ),
            paths,
        )

    def export_all(self, assets: Sequence[AssetRecord]) -> None:
        """Export every listed asset to the export folder, once the user agrees."""
        if not assets:
            QMessageBox.warning(
                self._parent,
                tr('ui.cache.cache_viewer.no_assets'),
                tr('ui.cache.cache_viewer.no_assets_to_export'),
            )
            return
        reply = QMessageBox.question(
            self._parent,
            tr('ui.cache.cache_viewer.export_all'),
            tr(
                'ui.cache.cache_viewer.export_value_to_the_export_folder',
                value0=tr_count(assets, 'count.asset.one', 'count.asset.other'),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        paths = self.export_many(assets)
        location = self.open_target(paths)[0]
        self.show_complete(
            tr('cache.export.complete_title'),
            tr(
                'cache.export.one_asset_location'
                if len(paths) == 1
                else 'cache.export.assets_location',
                count=len(paths),
                location=location,
            ),
            paths,
        )

    def export_game_dump(self, named_assets: Sequence[tuple[str, AssetRecord]]) -> None:
        """Save assets as a game dump: their IDs by name, grouped by type.

        This is the ``{TypeName: {AssetName: assetId}}`` JSON the PreJsons
        browser imports as a custom dump.
        """
        by_type: dict[str, dict[str, int]] = {}
        repeats: dict[tuple[str, str], int] = {}
        for name, asset in named_assets:
            raw_id = asset.get('id') or asset.get('asset_id')
            try:
                asset_id = int(cast('str | int', raw_id))
            except TypeError, ValueError:
                continue
            type_name = self._cache.get_type_name_for_asset(str(asset_id), asset['type'])
            bucket = by_type.setdefault(type_name, {})

            # A repeated name is numbered, so no asset is lost
            key = name
            if key in bucket:
                repeats[type_name, name] = repeats.get((type_name, name), 1) + 1
                key = f'{name} ({repeats[type_name, name]})'
            bucket[key] = asset_id
        if not by_type:
            return

        path, _ = QFileDialog.getSaveFileName(
            self._parent,
            tr('ui.cache.cache_viewer.export_game_dump'),
            'game_dump.json',
            tr('ui.cache.cache_viewer.json_files_json_all_files'),
        )
        if not path:
            return
        result = {type_name: by_type[type_name] for type_name in sorted(by_type)}
        Path(path).write_text(json.dumps(result, indent=2), encoding='utf-8')
        total = sum(len(names) for names in result.values())
        log_buffer.log('Scraper', f'Exported game dump ({total} assets) to {path}')
        self.show_complete(
            tr('cache.export.complete_title'),
            tr(
                'cache.export.game_dump_one_asset'
                if total == 1
                else 'cache.export.game_dump_assets',
                count=total,
                path=path,
            ),
            [Path(path)],
        )

    def export_slot_ktx2(self, asset_id: str) -> None:
        """Export a texture pack's per-slot KTX2s, and every Roblox mip pack captured for them."""
        if not asset_id:
            return
        slot_dir = self._cache.get_texturepack_slot_dir()
        found: list[tuple[Path, str]] = []
        for slot, name in _TEXTURE_SLOTS.items():
            source = slot_dir / f'{asset_id}_slot{slot}.ktx2'
            if source.exists():
                found.append((source, f'{asset_id}_slot{slot}_{name}.ktx2'))
            for pack in self._cache.get_texturepack_slot_pack_paths(asset_id, slot):
                pack_suffix = pack.name.split(f'{asset_id}_slot{slot}_', 1)[-1]
                found.append((pack, f'{asset_id}_slot{slot}_{name}_{pack_suffix}'))
        if not found:
            QMessageBox.information(
                self._parent,
                tr('ui.cache.cache_viewer.no_slot_ktx2_files'),
                tr('ui.cache.cache_viewer.no_slot_ktx2_files_found_for_pack', value0=asset_id),
            )
            return

        destination = QFileDialog.getExistingDirectory(
            self._parent,
            tr('ui.cache.cache_viewer.export_slot_ktx2_for_value', value0=asset_id),
            str(self._cache.export_dir),
        )
        if not destination:
            return
        directory = Path(destination)
        exported = [name for _source, name in found]
        for source, name in found:
            shutil.copy2(source, directory / name)
        self.show_complete(
            tr('cache.export.complete_title'),
            tr(
                'cache.export.one_slot_ktx2'
                if len(exported) == 1
                else 'cache.export.slot_ktx2_files',
                count=len(exported),
                destination=directory,
                files='\n'.join(exported),
            ),
            [directory / name for name in exported],
        )

    def export_texture_packs(self, assets: Sequence[AssetRecord]) -> None:
        """Export the captured slot KTX2s of each texture pack among some assets."""
        for asset in assets:
            if asset.get('type') == AssetType.TexturePack:
                self.export_slot_ktx2(str(asset['id']))

    def export_modified(
        self,
        asset: AssetRecord,
        export_format: ExportFormat,
        document: PreviewDocument,
        viewer: RbxmPreviewWidget,
    ) -> None:
        """Export a document as edited in the structure viewer, beside the asset's other exports."""
        try:
            path = self._write_modified(asset, export_format, document, viewer)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            QMessageBox.warning(
                self._parent,
                tr('ui.cache.cache_viewer.export_error'),
                tr('ui.cache.cache_viewer.failed_to_export_modified_rbxm_rbxmx_value', value0=exc),
            )
            log_buffer.log('Scraper', f'Failed to export modified RBXM/RBXMX: {exc}')
            return
        self.show_complete(
            tr('cache.export.complete_title'),
            tr('cache.export.modified_rbxm_location', location=path.parent),
            [path],
        )

    def _write_modified(
        self,
        asset: AssetRecord,
        export_format: ExportFormat,
        document: PreviewDocument,
        viewer: RbxmPreviewWidget,
    ) -> Path:
        asset_id = str(asset.get('id', ''))
        type_name = self._cache.get_asset_type_name(asset['type'])
        directory = self._cache.export_dir / export_format.folder / type_name
        directory.mkdir(parents=True, exist_ok=True)
        base = f'{self._file_name(asset_id) or asset_id}{_MODIFIED_SUFFIX}'
        if export_format is ExportFormat.MODIFIED_RBXM:
            path = directory / f'{base}.rbxm'
            path.write_bytes(viewer.export_rbxm_bytes(document))
        else:
            path = directory / f'{base}.rbxmx'
            path.write_bytes(viewer.export_rbxmx_bytes(document))
        log_buffer.log('Scraper', f'Exported modified RBXM/RBXMX to {path}')
        return path

    def convert_animation_rig(self, asset: AssetRecord, target: Rig) -> None:
        """Retarget an animation to the other player rig, saved where the user picks."""
        out, _ = QFileDialog.getSaveFileName(
            self._parent,
            tr('ui.cache.cache_viewer.save_converted_animation'),
            f'{asset.get("id", "animation")}_{str(target).lower()}.rbxmx',
            tr('ui.cache.cache_viewer.roblox_animation_rbxmx_all_files'),
        )
        if not out:
            return
        source = self._cache.get_asset_path(asset['id'], asset['type'])

        def convert() -> None:
            title = tr('ui.cache.cache_viewer.convert_error')
            if not source.exists():
                self._warning.emit(title, tr('ui.cache.cache_viewer.could_not_load_asset_data'))
                return
            try:
                animation.convert_rig(source, target, out=out)
            except (animation.AnimationError, OSError) as exc:
                self._warning.emit(
                    title, tr('ui.cache.cache_viewer.conversion_failed_value', value0=exc)
                )

        threading.Thread(target=convert, daemon=True, name='fleasion-convert-rig').start()

    # Telling the user

    def show_complete(self, title: str, message: str, paths: Sequence[Path]) -> None:
        """Say an export finished, with a button that opens where it went."""
        box = QMessageBox(self._parent)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setText(message)
        open_button = box.addButton(
            tr('ui.cache.cache_viewer.open_in_explorer'), QMessageBox.ButtonRole.ActionRole
        )
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if box.clickedButton() == open_button:
            self._open(paths)

    def open_target(self, paths: Sequence[Path]) -> tuple[Path, bool]:
        """Where to show some exports: the one file, selected, or the folder they share."""
        existing = [path for path in paths if path.exists()]
        if not existing:
            return self._cache.export_dir, False
        if len(existing) == 1:
            return existing[0], existing[0].is_file()
        folders = [path if path.is_dir() else path.parent for path in existing]
        if all(folder == folders[0] for folder in folders):
            return folders[0], False
        return Path(os.path.commonpath([str(folder) for folder in folders])), False

    def _open(self, paths: Sequence[Path]) -> None:
        """Open exports in the file manager, falling back to their folder, then the export folder."""
        target, select_file = self.open_target(paths)
        export_dir = self._cache.export_dir
        try:
            open_export_path(target, select_file=select_file, export_dir=export_dir)
        except (OSError, RuntimeError) as exc:
            log_buffer.log('Export', f'Could not open export target {target}: {exc}')
            fallback = target.parent if select_file else target if target.is_dir() else export_dir
            try:
                open_folder(fallback)
            except (OSError, RuntimeError) as fallback_exc:
                log_buffer.log('Export', f'Fallback open failed for {target}: {fallback_exc}')

    def _show_warning(self, title: str, message: str) -> None:
        QMessageBox.warning(self._parent, title, message)
