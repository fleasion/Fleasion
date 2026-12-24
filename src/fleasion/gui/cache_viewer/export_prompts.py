"""The cache viewer's exports, with the dialogs that ask where to write and tell what was written."""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from fleasion.cache.export import Exports, copy_slot_files, write_game_dump
from fleasion.localization import tr, tr_count
from fleasion.utils import log_buffer
from fleasion.utils.qt.clipboard import copy_file
from fleasion.utils.qt.jobs import Jobs
lazy from libfleasion import animation

from .export_progress import ExportProgress

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from libfleasion.animation import Rig
    from libfleasion.rbx import Document

    from fleasion.cache.export_formats import ExportFormat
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

        # One export at a time, as two may write the same files
        self._jobs = Jobs(self, limit=1)
        self._shutting_down = threading.Event()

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

        def done(path: Path | None) -> None:
            if path is None:
                self._on_failed()
                return
            self.show_complete(
                tr('cache.export.success_title'),
                tr('cache.export.asset_exported_to', path=path),
                [path],
            )

        self._jobs.run(
            lambda: self.exports.export_to(asset, Path(file_path)), done, self._on_failed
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

        self._export_many(tr('cache.context.export_selected'), assets, export_format, done)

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

        def done(paths: list[Path]) -> None:
            self.show_complete(
                tr('cache.export.complete_title'),
                tr(
                    'cache.export.one_asset_location'
                    if len(paths) == 1
                    else 'cache.export.assets_location',
                    count=len(paths),
                    location=self.exports.location(paths)[0],
                ),
                paths,
            )

        self._export_many(tr('ui.cache.cache_viewer.export_all'), assets, None, done)

    def _export_many(
        self,
        title: str,
        assets: Sequence[AssetRecord],
        export_format: ExportFormat | None,
        done: Callable[[list[Path]], None],
    ) -> None:
        """Export assets on a job, with a window counting them if it takes a while."""
        progress = ExportProgress(self._parent, title, len(assets))

        def export() -> list[Path]:
            return self.exports.export_many(
                assets,
                export_format,
                on_exported=progress.exported.emit,
                stopped=lambda: progress.stopped or self._shutting_down.is_set(),
            )

        def finished(paths: list[Path]) -> None:
            nothing_to_say = progress.stopped and not paths
            progress.finish()
            if not nothing_to_say:
                done(paths)

        def failed(error: str) -> None:
            progress.finish()
            self._on_failed(error)

        self._jobs.run(export, finished, failed)

    def copy_converted(self, asset: AssetRecord) -> None:
        """Convert an asset to the file other apps open, and put it on the clipboard."""

        def convert() -> Path | None:
            directory = Path(tempfile.gettempdir()) / 'fleasion_clipboard'
            directory.mkdir(exist_ok=True)
            return self.exports.copy_file(asset, directory)

        self._jobs.run(convert, self._on_converted, self._on_copy_failed)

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
        self._show_warning(
            tr('ui.cache.cache_viewer.error'),
            tr('ui.cache.cache_viewer.copy_error_value', value0=error),
        )

    def _on_failed(self, _error: str = '') -> None:
        # What went wrong is in the log
        QMessageBox.critical(
            self._parent,
            tr('ui.cache.cache_viewer.error'),
            tr('ui.cache.cache_viewer.failed_to_export_asset'),
        )

    def shutdown(self) -> None:
        """Stop after the asset being exported, before the viewer goes away."""
        self._shutting_down.set()
        self._jobs.wait()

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
