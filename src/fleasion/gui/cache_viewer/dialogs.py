"""The cache viewer's dialogs: the asset ID blacklist, and loading assets from Roblox by ID."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
lazy from PySide6.QtGui import QCloseEvent

from fleasion.cache.loader import AssetLoaderThread
from fleasion.cache.records import parse_ids
from fleasion.localization import tr, tr_count
from fleasion.utils import format_count, log_buffer
from fleasion.utils.qt.jobs import finish_in_background
from fleasion.widgets.text import style_text

if TYPE_CHECKING:
    from collections.abc import Collection

    from fleasion.cache.cache_manager import CacheManager
    from fleasion.cache.records import CacheScraperSource
    from fleasion.utils.roblox import web


def id_order(asset_id: str) -> int:
    """Sort key for blacklisted IDs, which a hand-edited settings file can fill with any text."""
    return int(asset_id) if asset_id.isdecimal() else 0


def _id_dialog(dialog: QDialog, title: str) -> tuple[QVBoxLayout, QTextEdit]:
    """Lay out a dialog for typing asset IDs, under a title and a hint."""
    dialog.resize(400, 350)
    layout = QVBoxLayout(dialog)
    heading = QLabel(title)
    style_text(heading, bold=True)
    layout.addWidget(heading)
    hint = QLabel(tr('ui.cache.cache_viewer.enter_asset_ids_separated_by_commas_spaces'))
    style_text(hint, tone='muted', point_size=9)
    hint.setWordWrap(True)
    layout.addWidget(hint)
    text_edit = QTextEdit()
    text_edit.setAcceptRichText(False)
    text_edit.setPlaceholderText(tr('ui.cache.cache_viewer.e_g_1818_1234567890_9876543210'))
    layout.addWidget(text_edit)
    return layout, text_edit


class BlacklistDialog(QDialog):
    """Edits the asset IDs the cache viewer leaves out of its table."""

    applied = Signal(list)
    """Emitted with the blacklisted IDs, as strings, when they are applied."""

    def __init__(self, blacklisted: Collection[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr('ui.cache.cache_viewer.blacklist_ids_2'))
        layout, self._text = _id_dialog(self, tr('ui.cache.cache_viewer.blacklisted_asset_ids'))
        if blacklisted:
            self._text.setPlainText(', '.join(sorted(blacklisted, key=id_order)))

        # Searching the IDs, with the status and Apply on the right
        self._search = QLineEdit()
        self._search.setPlaceholderText(tr('ui.cache.cache_viewer.search_ids'))
        self._search.returnPressed.connect(self._find_next)
        self._search.textChanged.connect(lambda: self._status.setText(''))
        self._last_query = ''
        self._status = QLabel('')
        style_text(self._status, tone='muted', point_size=9)
        apply_button = QPushButton(tr('ui.cache.cache_viewer.apply_blacklist'))
        apply_button.clicked.connect(self._apply)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self._search)
        row.addStretch()
        row.addWidget(self._status)
        row.addWidget(apply_button)
        layout.addLayout(row)

    def _find_next(self) -> None:
        """Select the next match of the search, wrapping around at the end."""
        query = self._search.text().strip()
        if not query:
            return
        if query != self._last_query:
            self._last_query = query
            self._text.moveCursor(self._text.textCursor().MoveOperation.Start)
        document = self._text.document()
        cursor = document.find(query, self._text.textCursor())
        if cursor.isNull():
            cursor = document.find(query)
        if cursor.isNull():
            self._status.setText(tr('ui.cache.cache_viewer.id_value_not_found', value0=query))
            style_text(self._status, tone='error', point_size=9)
            return
        self._text.setTextCursor(cursor)
        self._text.ensureCursorVisible()
        self._status.setText('')

    def _apply(self) -> None:
        ids = [str(asset_id) for asset_id in parse_ids(self._text.toPlainText())]
        self.applied.emit(ids)
        self._status.setText(
            tr(
                'ui.cache.cache_viewer.blacklist_applied_value',
                value0=tr_count(len(ids), 'count.id.one', 'count.id.other'),
            )
        )
        style_text(self._status, tone='success', point_size=9)
        if ids:
            log_buffer.log(
                'Scraper',
                f'Blacklist updated: {format_count(len(ids), "ID")} active — {", ".join(sorted(ids, key=int))}',
            )
        else:
            log_buffer.log('Scraper', 'Blacklist cleared')


class LoadAssetsDialog(QDialog):
    """Downloads assets into the cache by their IDs, without closing the rest of the app."""

    loaded = Signal(dict)
    """Emitted when a load finishes, with Roblox's `web.AssetMetadata` for each asset, by ID."""

    def __init__(
        self,
        cache_manager: CacheManager,
        cache_scraper: CacheScraperSource | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr('ui.cache.cache_viewer.load_assets'))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._cache_manager = cache_manager
        self._cache_scraper = cache_scraper
        self._loader: AssetLoaderThread | None = None
        layout, self._text = _id_dialog(self, tr('ui.cache.cache_viewer.load_assets_from_roblox'))
        self._status = QLabel('')
        style_text(self._status, tone='muted', point_size=9)
        self._load_button = QPushButton(tr('ui.cache.cache_viewer.load_asset_ids'))
        self._load_button.clicked.connect(self._load)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self._status)
        row.addWidget(self._load_button)
        layout.addLayout(row)
        self.finished.connect(self._stop_loader)

    def _load(self) -> None:
        if not self._text.toPlainText().strip():
            return
        asset_ids = parse_ids(self._text.toPlainText())
        if not asset_ids:
            self._status.setText(tr('ui.cache.cache_viewer.no_valid_asset_ids_found'))
            style_text(self._status, tone='error', point_size=9)
            return

        self._load_button.setEnabled(False)
        self._text.setReadOnly(True)
        self._status.setText(
            tr(
                'ui.cache.cache_viewer.loading_value',
                value0=tr_count(asset_ids, 'count.asset.one', 'count.asset.other'),
            )
        )
        style_text(self._status, tone='muted', point_size=9)
        log_buffer.log(
            'Scraper', f'[Load Asset] Starting load of {format_count(asset_ids, "asset ID")}'
        )
        self._stop_loader()
        loader = AssetLoaderThread(asset_ids, self._cache_manager, self._cache_scraper)
        loader.status_message.connect(self._status.setText)
        loader.finished_loading.connect(self._on_finished)
        self._loader = loader
        loader.start()

    def _on_finished(self, loaded: int, failed: int) -> None:
        metadata: dict[str, web.AssetMetadata] = (
            self._loader.metadata if self._loader is not None else {}
        )
        self._load_button.setEnabled(True)
        self._text.setReadOnly(False)
        if failed == 0:
            self._status.setText(
                tr(
                    'ui.cache.cache_viewer.done_loaded_value',
                    value0=tr_count(loaded, 'count.asset.one', 'count.asset.other'),
                )
            )
            style_text(self._status, tone='success', point_size=9)
        else:
            self._status.setText(
                tr(
                    'ui.cache.cache_viewer.done_loaded_value_failed_value',
                    value0=loaded,
                    value1=failed,
                )
            )
            style_text(self._status, tone='warning', point_size=9)
        log_buffer.log('Scraper', f'[Load Asset] Finished: {loaded} loaded, {failed} failed')
        self.loaded.emit(metadata)

    def _stop_loader(self) -> None:
        """Stop the loader without waiting, as a download under way can take a while to give up."""
        loader = self._loader
        self._loader = None
        if loader is not None:
            loader.stop()
            finish_in_background(loader)

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        self._stop_loader()
        super().closeEvent(event)
