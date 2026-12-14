"""The cache viewer's exports, with the dialogs that ask where to write and tell what was written."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from fleasion.cache.export import Exports, copy_slot_files, write_game_dump
from fleasion.localization import tr, tr_count
from fleasion.utils import log_buffer
lazy from libfleasion import animation

if TYPE_CHECKING:
    from collections.abc import Sequence

    from libfleasion.animation import Rig

    from fleasion.cache.export_formats import ExportFormat
    from fleasion.cache.rbxm.document import PreviewDocument
    from fleasion.cache.records import AssetRecord


class Exporter(QObject):
    """Exports assets for the cache viewer, asking the user where and telling them what was written."""

    _warning = Signal(str, str)
    """A warning's title and text, sent from a conversion thread to show on the GUI thread."""

    def __init__(self, parent: QWidget, exports: Exports) -> None:
        super().__init__(parent)
        self._parent = parent
        self.exports = exports
        """The exports this writes."""
        self._warning.connect(self._show_warning)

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
        path = self.exports.export_to(asset, Path(file_path))
        if not path:
            QMessageBox.critical(
                self._parent,
                tr('ui.cache.cache_viewer.error'),
                tr('ui.cache.cache_viewer.failed_to_export_asset'),
            )
            return
        self.show_complete(
            tr('cache.export.success_title'),
            tr('cache.export.asset_exported_to', path=path),
            [path],
        )

    def export_as(self, assets: Sequence[AssetRecord], export_format: ExportFormat) -> None:
        """Export the selected assets in a format, and say where they went."""
        if not assets:
            QMessageBox.warning(
                self._parent,
                tr('ui.cache.cache_viewer.no_selection'),
                tr('ui.cache.cache_viewer.please_select_assets_to_export'),
            )
            return
        paths = self.exports.export_many(assets, export_format)
        location = self.exports.location(paths)[0]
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
        paths = self.exports.export_many(assets)
        location = self.exports.location(paths)[0]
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
        """Save assets as a game dump, the JSON the PreJsons browser imports as a custom dump."""
        dump = self.exports.game_dump(named_assets)
        if not dump:
            return
        path, _ = QFileDialog.getSaveFileName(
            self._parent,
            tr('ui.cache.cache_viewer.export_game_dump'),
            'game_dump.json',
            tr('ui.cache.cache_viewer.json_files_json_all_files'),
        )
        if not path:
            return
        total = write_game_dump(dump, Path(path))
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
        """Export a texture pack's captured per-slot KTX2s to a folder the user picks."""
        if not asset_id:
            return
        found = self.exports.slot_files(asset_id)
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
            str(self.exports.directory),
        )
        if not destination:
            return
        directory = Path(destination)
        copies = copy_slot_files(found, directory)
        self.show_complete(
            tr('cache.export.complete_title'),
            tr(
                'cache.export.one_slot_ktx2'
                if len(copies) == 1
                else 'cache.export.slot_ktx2_files',
                count=len(copies),
                destination=directory,
                files='\n'.join(copy.name for copy in copies),
            ),
            copies,
        )

    def export_texture_packs(self, assets: Sequence[AssetRecord]) -> None:
        """Export the captured slot KTX2s of each texture pack among some assets."""
        for asset_id in self.exports.texture_packs(assets):
            self.export_slot_ktx2(asset_id)

    def export_modified(
        self, asset: AssetRecord, export_format: ExportFormat, document: PreviewDocument
    ) -> None:
        """Export a document as edited in the structure viewer, beside the asset's other exports."""
        try:
            path = self.exports.write_modified(asset, export_format, document)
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

    def convert_animation_rig(self, asset: AssetRecord, target: Rig) -> None:
        """Retarget an animation to another rig, saved where the user picks."""
        out, _ = QFileDialog.getSaveFileName(
            self._parent,
            tr('ui.cache.cache_viewer.save_converted_animation'),
            f'{asset.get("id", "animation")}_{str(target).lower()}.rbxmx',
            tr('ui.cache.cache_viewer.roblox_animation_rbxmx_all_files'),
        )
        if not out:
            return

        def convert() -> None:
            title = tr('ui.cache.cache_viewer.convert_error')
            try:
                self.exports.retarget(asset, target, Path(out))
            except FileNotFoundError:
                self._warning.emit(title, tr('ui.cache.cache_viewer.could_not_load_asset_data'))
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
            self.exports.reveal(paths)

    def _show_warning(self, title: str, message: str) -> None:
        QMessageBox.warning(self._parent, title, message)
