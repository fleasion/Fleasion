"""The cache viewer's exports, with the dialogs that ask where to write and tell what was written."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from fleasion.cache.export import Exports, copy_slot_files, write_game_dump
from fleasion.localization import tr
from fleasion.utils import log_buffer
from fleasion.utils.qt.clipboard import copy_file
from fleasion.utils.qt.jobs import Jobs

from .export_progress import ExportProgress
from .export_queue import export_queue

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from libfleasion.animation import Rig
    from libfleasion.rbx import Document

    from fleasion.cache.export_formats import ExportFormat
    from fleasion.cache.records import AssetRecord


class Exporter(QObject):
    """Exports assets for the cache viewer, asking the user where and telling them what was written."""

    exported = Signal(object)
    """Emitted with the assets of an export, as naming them can correct their types in the cache."""

    def __init__(self, parent: QWidget, exports: Exports) -> None:
        super().__init__()
        self._parent: QWidget | None = parent
        self.exports = exports
        """The exports this writes."""

        self._progress: set[ExportProgress] = set()

        # In the order asked for, so the clipboard ends up with the last one
        self._conversions = Jobs(self, limit=1)

    def stop_conversions(self) -> None:
        """Drop the conversions not started yet, and wait for the one that is."""
        self._conversions.wait()

    def detach(self) -> None:
        """Let exports carry on in a window of their own, as the widget they started from goes away."""
        self._parent = None
        self._conversions.advance()
        for progress in self._progress:
            progress.detach()

    # Exports

    def export_as(self, assets: Sequence[AssetRecord], export_format: ExportFormat) -> None:
        """Export the selected assets in a format, and say where they went."""
        if not assets:
            QMessageBox.warning(
                self._parent,
                tr('ui.cache.cache_viewer.no_selection'),
                tr('ui.cache.cache_viewer.please_select_assets_to_export'),
            )
            return

        def done(paths: list[Path]) -> None:
            self.show_complete(
                tr('cache.export.complete_title'),
                tr(
                    'cache.export.one_asset_as_format'
                    if len(paths) == 1
                    else 'cache.export.assets_as_format',
                    count=len(paths),
                    export_format=export_format.label,
                    location=self.exports.location(paths)[0],
                ),
                paths,
            )

        self._export_many(assets, export_format, done)

    def _export_many(
        self,
        assets: Sequence[AssetRecord],
        export_format: ExportFormat,
        done: Callable[[list[Path]], None],
    ) -> None:
        """Export assets on a job, with a window counting them if it takes a while."""
        progress = ExportProgress(self._parent, tr('cache.context.export_selected'), len(assets))
        self._progress.add(progress)

        def export() -> list[Path]:
            return self.exports.export_many(
                assets,
                export_format,
                on_exported=progress.exported.emit,
                stopped=progress.is_stopped,
            )

        def finished(paths: list[Path]) -> None:
            self._progress.discard(progress)
            self.exported.emit(assets)
            if paths or not progress.is_stopped():
                done(paths)

        def failed(error: str) -> None:
            self._progress.discard(progress)
            self._show_export_error(error)

        export_queue().run(progress, export, finished, failed)

    def copy_converted(self, asset: AssetRecord) -> None:
        """Convert an asset to the file other apps open, and put it on the clipboard."""

        def convert() -> Path | None:
            directory = Path(tempfile.gettempdir()) / 'fleasion_clipboard'
            directory.mkdir(exist_ok=True)
            return self.exports.copy_file(asset, directory)

        self._conversions.run(convert, self._on_converted, self._on_copy_failed)

    def _on_converted(self, path: Path | None) -> None:
        if path is None or not path.exists():
            return
        try:
            copy_file(path)
        except (OSError, RuntimeError) as exc:
            self._on_copy_failed(str(exc))
            return
        log_buffer.log('Scraper', f'Copied file to clipboard: {path.name}')
        QMessageBox.information(
            self._parent,
            tr('ui.cache.cache_viewer.success'),
            tr('ui.cache.cache_viewer.file_copied_to_clipboard_value_you_can', value0=path.name),
        )

    def _on_copy_failed(self, error: str) -> None:
        QMessageBox.warning(
            self._parent,
            tr('ui.cache.cache_viewer.error'),
            tr('ui.cache.cache_viewer.copy_error_value', value0=error),
        )

    def export_game_dump(self, named_assets: Sequence[tuple[str, AssetRecord]]) -> None:
        """Save assets as a game dump, the JSON the PreJsons browser imports as a custom dump."""
        dump = self.exports.game_dump(named_assets)
        self.exported.emit([asset for _name, asset in named_assets])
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
        try:
            total = write_game_dump(dump, Path(path))
        except OSError as exc:
            self._show_export_error(str(exc))
            return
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
        try:
            copies = copy_slot_files(found, directory)
        except OSError as exc:
            self._show_export_error(str(exc))
            return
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
        self, asset: AssetRecord, export_format: ExportFormat, document: Document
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

        def warn(error: str) -> None:
            QMessageBox.warning(
                self._parent,
                tr('ui.cache.cache_viewer.convert_error'),
                tr('ui.cache.cache_viewer.conversion_failed_value', value0=error),
            )

        self._conversions.run(
            lambda: self.exports.retarget(asset, target, Path(out)), lambda _none: None, warn
        )

    # Telling the user

    def _show_export_error(self, error: str) -> None:
        log_buffer.log('Scraper', f'Export failed: {error}')
        QMessageBox.critical(
            self._parent,
            tr('ui.cache.cache_viewer.error'),
            f'{tr("ui.cache.cache_viewer.failed_to_export_asset")}\n\n{error}',
        )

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
        box.deleteLater()
        if box.clickedButton() == open_button:
            self.exports.reveal(paths)
