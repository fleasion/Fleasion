"""The cache viewer tab: the table of cached assets, its actions, and the preview of the selected one."""

from __future__ import annotations

import contextlib
import webbrowser
from functools import partial
from typing import (
    TYPE_CHECKING,
    Final,
    cast,
    override,
)

from PySide6.QtCore import (
    QPoint,
    QSignalBlocker,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
lazy from libfleasion.animation import Rig
lazy from libfleasion.asset import classify

from fleasion.cache.asset_content import content_of, payload_override
from fleasion.cache.asset_types import (
    TypeFilter,
    asset_type_display_name,
    record_type_label,
)
from fleasion.cache.cache_manager import CacheManager, entry_content
from fleasion.cache.drafts import Drafts
from fleasion.cache.export import MODIFIED_FORMATS, Exports, other_rig
from fleasion.cache.export_formats import ExportFormat
from fleasion.cache.loader import cached_texture
from fleasion.cache.names import NameResolver
from fleasion.cache.preview.content import PreviewAsset, format_size
from fleasion.cache.records import (
    ALL_SEARCH_COL_KEYS,
    DEFAULT_SEARCH_COL_KEYS,
    AssetRecord,
    CacheScraperSource,
    asset_key,
    creator_page_url,
    matches_search,
)
from fleasion.gui.page_margins import PageMargins
from fleasion.localization import tr, tr_count
from fleasion.utils import format_count, log_buffer, open_folder
from fleasion.utils.qt.gui_work import GuiWork
from fleasion.utils.qt.jobs import Jobs
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.widgets.preview.panel import PreviewPanel
from fleasion.widgets.spacing import GAP, page_content_margins
from fleasion.widgets.tab_footer import TabFooter
from fleasion.widgets.type_filter_popup import CategoryFilterPopup
lazy from fleasion.gui.delete_cache import ClearCacheButton
lazy from fleasion.utils.roblox import web
lazy from libfleasion import animation

from .columns import (
    Column,
    ColumnFilterPopup,
    search_columns,
)
from .config import set_tray_cache_scraper_enabled
from .context_menu import CreatorField, MenuHandlers, asset_menu
from .dialogs import BlacklistDialog, LoadAssetsDialog, id_order
from .export_prompts import Exporter
from .export_queue import export_queue
from .popups import open_beside
from .table import AssetTable
from .type_prober import TypeProber

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from libfleasion.rbx import Document
    from PySide6.QtGui import QCloseEvent, QResizeEvent, QShowEvent

    from fleasion.cache.records import AssetKey
    from fleasion.config.settings import Layout, Settings
    from fleasion.gui.replacer_tab import ReplacerTab

_UPDATE_CHECK_MS: Final = 3000
"""How often the cache is checked for new assets."""

_REFRESH_DEBOUNCE_MS: Final = 300
_TYPE_PROBE_DEBOUNCE_MS: Final = 60


class CacheViewerTab(QWidget):
    """Tab for viewing and managing cached Roblox assets."""

    initial_population_finished = Signal()
    """Emitted once the table lists the cache for the first time."""

    def __init__(
        self,
        cache_manager: CacheManager,
        cache_scraper: CacheScraperSource | None = None,
        parent: QWidget | None = None,
        settings: Settings | None = None,
        *,
        layout: Layout | None = None,
        defer_setup: bool = False,
        show_preview_title: bool = False,
    ) -> None:
        super().__init__(parent)
        self._show_preview_title = show_preview_title
        self.replacer_tab: ReplacerTab | None = None
        self.cache_manager = cache_manager
        self.cache_scraper = cache_scraper
        self._settings = settings
        self._layout = layout
        self._active_filters: set[TypeFilter] = set()
        self._active_search_cols: set[str] = self._load_search_cols()
        self._blacklisted_ids = self._load_blacklist()

        # What the resolver knows of each asset, and the table that shows it
        show_names = settings.show_names if settings is not None else True
        self._show_names = show_names
        self._names = NameResolver(cache_manager, enabled=lambda: self._show_names, parent=self)
        self._asset_info = self._names.asset_info
        self.table = AssetTable(
            cache_manager,
            self._names,
            layout=layout,
            show_names=show_names,
            show_creator_ids=settings.show_creator_id if settings is not None else False,
        )
        self._exporter = Exporter(self, Exports(cache_manager, self._resolved_name))
        self._shutting_down = False
        self._ui_ready = False
        self._page_content_layout: QVBoxLayout | None = None

        # The first listing fills the table a little at a time
        self._listed_revision: int | None = None
        self._unseen_revision: int | None = None
        self.initial_population_ready = False
        self._table_population = GuiWork(self)
        self._table_population.finished.connect(self._finish_initial_population)
        self.destroyed.connect(self._names.request_stop)

        self._drafts = Drafts()
        self._previewed: tuple[AssetKey, str] | None = None
        self._searches = Jobs(self)
        self._unseen_listings = Jobs(self, limit=1)
        self._deletions = Jobs(self)
        self._type_prober = TypeProber(cache_manager, self)

        # Typing and picking filters list the assets again once they pause
        self._refresh_debounce = QTimer(self)
        self._refresh_debounce.setSingleShot(True)
        self._refresh_debounce.setInterval(_REFRESH_DEBOUNCE_MS)
        self._refresh_debounce.timeout.connect(self._refresh_assets)

        self._type_probe_debounce = QTimer(self)
        self._type_probe_debounce.setSingleShot(True)
        self._type_probe_debounce.setInterval(_TYPE_PROBE_DEBOUNCE_MS)
        self._type_probe_debounce.timeout.connect(self._probe_nearby_types)

        if not defer_setup:
            for _ in self.build_ui():
                pass

    def _load_blacklist(self) -> set[str]:
        """The asset IDs the user left out of the table."""
        blacklist = (
            set(self._settings.scraper_blacklist) if self._settings is not None else set[str]()
        )
        if blacklist:
            ids = sorted(blacklist, key=id_order)
            log_buffer.log(
                'Scraper',
                f'Loaded blacklist: {format_count(ids, "ID")} active — {", ".join(ids)}',
            )
        return blacklist

    def build_ui(self) -> Generator[None]:
        yield from self._build_ui()
        self._ui_ready = True
        self.table.columns_changed.connect(self._auto_snap_splitter)
        self.set_proxy_features_enabled(self._proxy_features_enabled())
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._check_for_updates)
        self._refresh_timer.start(_UPDATE_CHECK_MS)

        self._type_prober.corrected.connect(self.table.redraw)
        self._exporter.exported.connect(self.table.redraw)
        self.table.rows_changed.connect(self._schedule_type_probes)
        self.table.verticalScrollBar().valueChanged.connect(self._schedule_type_probes)

        # Load persisted resolved names from index
        self._names.load_persisted()

        # Connect background-thread signals to GUI-thread slots.
        self._names.resolved.connect(self._on_names_resolved)

        # Refresh to show persisted names
        QTimer.singleShot(0, self._refresh_assets)

        self._names.start()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    def shutdown(self) -> None:
        """Stop owned background workers before Qt destroys this tab."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._table_population.cancel()
        self._names.request_stop()
        if not self._ui_ready:
            return
        for timer in (self._refresh_timer, self._refresh_debounce, self._type_probe_debounce):
            timer.stop()

        self.preview.shutdown()
        self._exporter.detach()
        for dialog in self.findChildren(LoadAssetsDialog):
            dialog.close()
        for jobs in (self._searches, self._unseen_listings, self._deletions):
            jobs.wait()
        self._type_prober.reset()
        self._names.stop()

    @override
    def showEvent(self, event: QShowEvent) -> None:
        """List what the cache stored while the tab was hidden."""
        super().showEvent(event)
        if self._ui_ready:
            self._check_for_updates()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        """Stop background workers before the tab is destroyed."""
        self.shutdown()
        super().closeEvent(event)

    def _auto_snap_splitter(self) -> None:
        """Resize the splitter so the preview gets the space the table does not need."""
        total = self.splitter.width()
        if self.preview_panel.isHidden() or total <= 0:
            return
        table_min = self.table.wanted_width()
        splitter_handle = self.splitter.handleWidth()

        if table_min + splitter_handle < total:
            self.splitter.setSizes([table_min, total - table_min - splitter_handle])
        else:
            table_w = max(int(total * 0.6), table_min)
            preview_w = max(total - table_w - splitter_handle, 50)
            self.splitter.setSizes([table_w, preview_w])

    # resizeEvent - update splitter continuously as main window resizes

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # Snap splitter in real-time if preview is open
        if self._ui_ready and not self.preview_panel.isHidden():
            self._auto_snap_splitter()

    def _build_ui(self) -> Generator[None]:
        """Setup the UI."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        self._page_content_layout = content_layout
        PageMargins(content_layout, page_content_margins)
        content_layout.setSpacing(GAP)
        layout.addWidget(content, 1)

        # Filters (includes scraper toggle and stats)
        self._create_filters(content_layout)
        yield

        # Splitter for table and preview
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)

        # Left side: Asset table
        table_widget = QWidget()
        table_layout = QVBoxLayout()
        table_layout.setContentsMargins(0, 0, 0, 0)
        self._create_table(table_layout)
        table_widget.setLayout(table_layout)
        self.splitter.addWidget(table_widget)
        yield

        # Right side: Preview panel
        self.preview_panel = self._create_preview_panel()
        self.splitter.addWidget(self.preview_panel)
        yield

        # Set splitter sizes (table gets more space initially)
        self.splitter.setSizes([600, 300])

        # Initially hide the preview panel (as requested: hide if no asset selected)
        self.preview_panel.setHidden(True)

        content_layout.addWidget(self.splitter, stretch=1)

        # Actions
        self._create_actions(layout)
        yield

    def _create_filters(self, parent_layout: QVBoxLayout) -> None:
        """Create filter controls."""
        filter_group = QGroupBox(tr('ui.cache.cache_viewer.filters'))
        filter_layout = QHBoxLayout()

        # Search box first
        filter_layout.addWidget(QLabel(tr('ui.cache.cache_viewer.search')))
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText(tr('ui.cache.cache_viewer.search_columns'))
        self.search_box.textChanged.connect(self._on_search_text_changed)
        filter_layout.addWidget(self.search_box)

        # Type selector second
        self.filter_btn = QPushButton(tr('ui.cache.cache_viewer.type_all_types'))
        self.filter_btn.clicked.connect(self._show_filter_popup)
        filter_layout.addWidget(self.filter_btn)

        # Search columns picker
        self.search_col_btn = QPushButton(tr('ui.cache.cache_viewer.search_columns_all'))
        self.search_col_btn.clicked.connect(self._show_search_col_popup)
        self._update_search_col_btn()
        filter_layout.addWidget(self.search_col_btn)

        filter_layout.addStretch()

        # Cache scraper toggle - reflect actual scraper state
        self.scraper_toggle = QCheckBox(tr('ui.cache.cache_viewer.enable_cache_scraper'))
        scraper_enabled = self.cache_scraper.enabled if self.cache_scraper else False
        self.scraper_toggle.setChecked(scraper_enabled)
        self.scraper_toggle.stateChanged.connect(self._toggle_scraper)
        filter_layout.addWidget(self.scraper_toggle)

        sep2 = QLabel(tr('ui.cache.cache_viewer.text'))
        filter_layout.addWidget(sep2)

        # Stats labels
        self.stats_total_label = QLabel(tr('ui.cache.cache_viewer.total_0_assets'))
        filter_layout.addWidget(self.stats_total_label)

        sep3 = QLabel(tr('ui.cache.cache_viewer.text'))
        filter_layout.addWidget(sep3)

        self.stats_size_label = QLabel(tr('ui.cache.cache_viewer.size_0_b'))
        filter_layout.addWidget(self.stats_size_label)

        filter_group.setLayout(filter_layout)
        parent_layout.addWidget(filter_group)

    def _show_filter_popup(self) -> None:
        self.popup = CategoryFilterPopup(self, self._active_filters)
        self.popup.filters_changed.connect(self._on_filters_changed)

        open_beside(self.popup, self.filter_btn)
        self.popup.deleteLater()

    def _on_search_text_changed(self, _text: str) -> None:
        self._refresh_debounce.start()

    def _on_filters_changed(self, filters: set[TypeFilter]) -> None:
        self._active_filters = set(filters)
        count = len(self._active_filters)
        if count == 0:
            self.filter_btn.setText(tr('ui.cache.cache_viewer.type_all_types'))
        elif count == 1:
            tid = next(iter(self._active_filters))
            name = asset_type_display_name(tid)
            self.filter_btn.setText(tr('ui.cache.cache_viewer.type_value', value0=name))
        else:
            self.filter_btn.setText(tr('ui.cache.cache_viewer.value_filters', value0=count))

        self._refresh_debounce.start()

    # Search columns picker

    def _load_search_cols(self) -> set[str]:
        if self._layout is None:
            return set(DEFAULT_SEARCH_COL_KEYS)
        saved = self._layout.scraper_search_columns
        valid = {key for key in saved if key in ALL_SEARCH_COL_KEYS}
        return valid or set(DEFAULT_SEARCH_COL_KEYS)

    def _save_search_cols(self) -> None:
        if self._layout is None:
            return
        self._layout.scraper_search_columns = sorted(self._active_search_cols)

    def _update_search_col_btn(self) -> None:
        cols = self._active_search_cols
        if cols >= ALL_SEARCH_COL_KEYS:
            self.search_col_btn.setText(tr('ui.cache.cache_viewer.search_columns_all'))
        elif not cols:
            self.search_col_btn.setText(tr('ui.cache.cache_viewer.search_columns_none'))
        elif len(cols) == 1:
            key = next(iter(cols))
            label = next(
                (label for column_key, label, _default in search_columns() if column_key == key),
                key,
            )
            self.search_col_btn.setText(
                tr('ui.cache.cache_viewer.search_columns_value', value0=label)
            )
        else:
            self.search_col_btn.setText(
                tr('ui.cache.cache_viewer.search_columns_value_selected', value0=len(cols))
            )

    def _show_search_col_popup(self) -> None:
        self._col_popup = ColumnFilterPopup(self, self._active_search_cols)
        self._col_popup.cols_changed.connect(self._on_search_cols_changed)

        open_beside(self._col_popup, self.search_col_btn)
        self._col_popup.deleteLater()

    def _on_search_cols_changed(self, cols: set[str]) -> None:
        self._active_search_cols = cols
        self._update_search_col_btn()
        self._save_search_cols()
        self._refresh_debounce.start()

    def _create_table(self, parent_layout: QVBoxLayout) -> None:
        """Add the asset table, and follow what the user does in it."""
        self.table.currentItemChanged.connect(self._on_selection_changed)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        parent_layout.addWidget(self.table)

    def _create_preview_panel(self) -> PreviewPanel:
        """Create the panel previewing the selected asset."""
        self.preview = PreviewPanel(
            placeholder=tr('ui.cache.cache_viewer.select_an_asset_to_preview'),
            settings=self._settings,
            texture_source=partial(cached_texture, self.cache_manager, self.cache_scraper),
            export_slots=True,
            show_title=self._show_preview_title,
        )
        self.preview.export_slots_requested.connect(self._exporter.export_slot_ktx2)
        return self.preview

    def _create_actions(self, parent_layout: QVBoxLayout) -> None:
        """Create action buttons."""
        footer_widget = TabFooter()
        actions_layout = footer_widget.content_layout

        self._delete_db_btn = QPushButton(tr('ui.cache.cache_viewer.delete_db'))
        self._delete_db_btn.clicked.connect(self._clear_cache)
        actions_layout.addWidget(self._delete_db_btn)

        actions_layout.addWidget(ClearCacheButton())

        self.stop_preview_btn = QPushButton(tr('ui.cache.cache_viewer.stop_preview'))
        self.stop_preview_btn.clicked.connect(self._stop_preview)
        self.stop_preview_btn.hide()
        self.preview.shown.connect(self.stop_preview_btn.show)
        actions_layout.addWidget(self.stop_preview_btn)

        # Animations and solid models can also show the document holding them
        self.rbxm_view_btn = QPushButton(tr('ui.cache.cache_viewer.swap_to_rbxm_view'))
        self.rbxm_view_btn.clicked.connect(self._swap_to_rbxm_view)
        self.rbxm_view_btn.hide()
        self.preview.structure_available.connect(self.rbxm_view_btn.setVisible)
        actions_layout.addWidget(self.rbxm_view_btn)

        actions_layout.addStretch()

        blacklist_btn = QPushButton(tr('ui.cache.cache_viewer.blacklist_ids'))
        blacklist_btn.clicked.connect(self._show_blacklist_dialog)
        actions_layout.addWidget(blacklist_btn)

        load_asset_btn = QPushButton(tr('ui.cache.cache_viewer.load_asset'))
        load_asset_btn.clicked.connect(self._show_load_asset_dialog)
        actions_layout.addWidget(load_asset_btn)

        open_cache_btn = QPushButton(tr('ui.cache.cache_viewer.open_cache_folder'))
        open_cache_btn.clicked.connect(lambda: open_folder(self.cache_manager.cache_dir))
        actions_layout.addWidget(open_cache_btn)

        open_export_btn = QPushButton(tr('ui.cache.cache_viewer.open_export_folder'))
        open_export_btn.clicked.connect(lambda: open_folder(self.cache_manager.export_dir))
        actions_layout.addWidget(open_export_btn)

        parent_layout.addWidget(footer_widget)

    # Listing assets

    def _check_for_updates(self) -> None:
        """Update the stats, and list the assets again if any were stored, changed or deleted.

        Rows wait while the tab is hidden, as nobody sees them, but new assets
        still get their names resolved.
        """
        self._update_stats()

        # The first listing is queued or under way
        if self._listed_revision is None or self._table_population.running:
            return

        # One that failed is tried again, as the tab stays disabled until it succeeds
        if self.initial_population_ready:
            if self.cache_manager.revision == self._listed_revision:
                return
            if not self.isVisible():
                self._resolve_unseen_assets()
                return
        self._refresh_assets()

    def _resolve_unseen_assets(self) -> None:
        """Have the assets stored while the tab is hidden named, once per change to the cache."""
        revision = self.cache_manager.revision
        if revision != self._unseen_revision:
            self._unseen_revision = revision
            self._unseen_listings.run(
                self._listed_assets, lambda _assets: None, lambda _error: None
            )

    def _update_stats(self) -> None:
        """Show how much the cache holds."""
        stats = self.cache_manager.get_cache_stats()
        self.stats_total_label.setText(
            tr('ui.cache.cache_viewer.total_value_assets', value0=stats['total_assets'])
        )
        self.stats_size_label.setText(
            tr('ui.cache.cache_viewer.size_value', value0=format_size(stats['total_size']))
        )

    def _listed_assets(self) -> list[AssetRecord]:
        """The assets the filters and blacklist leave, newest first.

        The name resolver learns of each one, so assets a search hides or
        that have no row yet are resolved too.
        """
        assets = cast('list[AssetRecord]', self.cache_manager.list_assets(self._active_filters))
        if self._blacklisted_ids:
            assets = [asset for asset in assets if asset['id'] not in self._blacklisted_ids]
        for asset in assets:
            self._names.info_of(asset)
        return assets

    def _refresh_assets(self) -> None:
        """List the assets that pass the filters, the blacklist and the search."""
        if self._shutting_down:
            return

        # Noted first, so assets stored from here on are noticed at the next check
        first = self._listed_revision is None
        self._listed_revision = self.cache_manager.revision
        self._update_stats()
        assets = self._listed_assets()

        # A search still running is for an older listing
        self._searches.advance()
        text = self.search_box.text().strip().lower()
        if text:
            columns = frozenset(self._active_search_cols)
            self._searches.run(
                lambda: [
                    asset
                    for asset in assets
                    if matches_search(asset, text, self._asset_info.get(asset['id'], {}), columns)
                ],
                self._show_assets,
                lambda _error: None,
            )
        elif first:
            self._table_population.start(self.table.fill(assets))
        else:
            self._show_assets(assets)

    def _finish_initial_population(self) -> None:
        if not self.initial_population_ready:
            self.initial_population_ready = True
            self.initial_population_finished.emit()

    def _show_assets(self, assets: list[AssetRecord]) -> None:
        """Show these assets, cancelling any unfinished startup population."""
        if self._shutting_down:
            return
        self._table_population.cancel()
        if not self.table.update_rows(assets):
            for _ in self.table.fill(assets):
                pass
        self._refresh_open_preview()
        self._finish_initial_population()

    def _refresh_open_preview(self) -> None:
        """Reload the open preview when the cache upgrades its asset in place."""
        if self._previewed is None or self.preview_panel.isHidden():
            return
        current = self.table.current_record()
        if current is None:
            return
        key = asset_key(current)
        prev_key, prev_hash = self._previewed
        if key != prev_key or current.get('hash', '') == prev_hash:
            return

        # Keep unsaved edits in the structure viewer
        if self.preview.modified_document() is not None:
            return
        self._set_preview_title(current['id'], current)
        self._preview_selected_asset(current, current['type'], current['id'])

    def _schedule_type_probes(self, *_args: object) -> None:
        """Check the types of the assets near the view, once it settles."""
        if not self._shutting_down:
            self._type_probe_debounce.start()

    def _probe_nearby_types(self) -> None:
        self._type_prober.probe(self.table.nearby_records())

    def _toggle_scraper(self, state: int) -> None:
        """Toggle cache scraper on/off."""
        enabled = bool(state)
        tray = getattr(self.window(), '_system_tray', None)
        if tray is not None and set_tray_cache_scraper_enabled(tray, enabled):
            return
        if self.cache_scraper:
            self.cache_scraper.set_enabled(enabled)

    def _proxy_features_enabled(self) -> bool:
        if self._settings is None:
            return True
        return self._settings.proxy_features_enabled

    def set_proxy_features_enabled(self, enabled: bool) -> None:
        """Keep scraper browsing available while blocking proxy-only actions."""
        if hasattr(self, 'scraper_toggle'):
            self.scraper_toggle.setEnabled(enabled)
            self.scraper_toggle.setToolTip(
                ''
                if enabled
                else tr('ui.cache.cache_viewer.enable_proxy_features_in_settings_to_use')
            )

    def set_cache_scraper_enabled(self, enabled: bool) -> None:
        """Update the scraper toggle without re-emitting the toggle signal."""
        if hasattr(self, 'scraper_toggle'):
            with QSignalBlocker(self.scraper_toggle):
                self.scraper_toggle.setChecked(enabled)

    def set_show_names(self, enabled: bool) -> None:
        """Show resolved names instead of hashes in the asset table."""
        if enabled != self._show_names:
            self._show_names = enabled
            self.table.set_show_names(enabled=enabled)

    def set_show_creator_id(self, enabled: bool) -> None:
        """Show creator IDs in the creator column."""
        self.table.set_show_creator_ids(enabled=enabled)

    def _on_deleted(self, counts: tuple[int, int]) -> None:
        """List what is left, and say how many assets were deleted and how many failed to be."""
        deleted_count, failed_count = counts
        self._refresh_assets()

        total = deleted_count + failed_count
        if failed_count == 0:
            QMessageBox.information(
                self,
                tr('ui.cache.cache_viewer.success'),
                tr(
                    'ui.cache.cache_viewer.deleted_value',
                    value0=tr_count(deleted_count, 'count.asset.one', 'count.asset.other'),
                ),
            )
        else:
            QMessageBox.warning(
                self,
                tr('ui.cache.cache_viewer.partial_success'),
                tr(
                    'ui.cache.cache_viewer.deleted_value_value_value_failed_to_delete',
                    value0=deleted_count,
                    value1=tr_count(total, 'count.asset.one', 'count.asset.other'),
                    value2=tr_count(failed_count, 'count.asset.one', 'count.asset.other'),
                ),
            )

        log_buffer.log(
            'Scraper',
            f'Batch deletion completed: {deleted_count} deleted, {failed_count} failed',
        )

    def _on_deletion_failed(self, error: str) -> None:
        QMessageBox.critical(self, tr('ui.cache.cache_viewer.error'), error)

    def _on_names_resolved(self, asset_ids: list[str]) -> None:
        """Show what the name resolver found, and search again as more may match now."""
        self.table.show_resolved(asset_ids)
        if self.search_box.text().strip():
            self._refresh_debounce.start()

    def _resolved_name(self, asset_id: str) -> str | None:
        """The name Roblox gives an asset, if it resolved."""
        return self._asset_info.get(asset_id, {}).get('resolved_name')

    def _selected_assets(self) -> list[AssetRecord]:
        """The selected assets, top to bottom."""
        return [asset for _name, asset in self.table.selected()]

    def _delete_selected(self) -> None:
        """Delete the selected assets using background worker thread."""
        assets = self._selected_assets()
        if not assets:
            return

        # Confirm deletion
        reply = QMessageBox.question(
            self,
            tr('ui.cache.cache_viewer.delete_assets'),
            tr(
                'ui.cache.cache_viewer.delete_value',
                value0=tr_count(assets, 'count.asset.one', 'count.asset.other'),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )

        if reply == QMessageBox.StandardButton.Yes:
            keys = [asset_key(asset) for asset in assets]
            self._deletions.run(
                lambda: self.cache_manager.delete_assets_batch(keys),
                self._on_deleted,
                self._on_deletion_failed,
            )

    def _clear_cache(self) -> None:
        """Delete everything the cache holds, once the user agrees."""
        reply = QMessageBox.question(
            self,
            tr('ui.cache.cache_viewer.delete_database'),
            tr('ui.cache.cache_viewer.this_will_delete_all_cached_assets_and'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # Whatever reads the cache would bring back folders that are being
        # deleted. An export is waited for on the queue, as it may be downloading
        self._type_probe_debounce.stop()
        self._type_prober.reset()
        self._deletions.wait()
        self._exporter.stop_conversions()
        self._delete_db_btn.setEnabled(False)
        export_queue().run_alone(
            self._delete_cache, self._on_cache_deleted, self._on_cache_deletion_failed
        )

    def _delete_cache(self) -> None:
        """Delete the cache, and have the scraper forget what it stored, off the GUI thread."""
        reset_scraper = getattr(self.cache_scraper, 'reset_for_cache_clear', None)
        if callable(reset_scraper):
            reset_scraper()
        elif self.cache_scraper is not None:
            self.cache_scraper.clear_tracking()
        self.cache_manager.delete_everything()

    def _on_cache_deleted(self, _none: None) -> None:
        log_buffer.log('Scraper', 'Database deleted and reset')
        if self._shutting_down:
            return
        self._delete_db_btn.setEnabled(True)
        self._asset_info.clear()
        self._refresh_assets()
        QMessageBox.information(
            self,
            tr('ui.cache.cache_viewer.success'),
            tr('ui.cache.cache_viewer.database_deleted_successfully'),
        )

    def _on_cache_deletion_failed(self, error: str) -> None:
        if self._shutting_down:
            return
        self._delete_db_btn.setEnabled(True)
        QMessageBox.critical(
            self,
            tr('ui.cache.cache_viewer.error'),
            tr('ui.cache.cache_viewer.failed_to_delete_database_value', value0=error),
        )

    def _set_preview_title(self, asset_id: str, asset: AssetRecord) -> None:
        info = self._asset_info.get(asset_id, {})
        resolved = info.get('resolved_name') if info else None
        display = resolved or asset.get('hash') or asset_id
        if len(display) > 60:
            display = display[:57] + '...'
        self.preview.title_label.setText(tr('ui.cache.cache_viewer.preview_value', value0=display))

    def _preview_selected_asset(
        self,
        asset: AssetRecord,
        asset_type: int,
        asset_id: str,
    ) -> None:
        self._previewed = ((asset_id, asset_type), asset.get('hash', ''))
        data = self.cache_manager.get_asset(asset_id, asset_type)
        if not data:
            self.preview.show_text(tr('cache.preview.failed_to_load_asset', asset_id=asset_id))
            return
        kind = classify(data)
        override = payload_override(asset_type, kind)
        if override is not None and entry_content(asset) is not override:
            self.cache_manager.set_content(asset_id, asset_type, override)
            self.table.redraw([asset])

        # An edited structure is kept for its asset until the cache replaces it.
        # The draft on show is saved under its own asset before the key moves on
        draft = self._draft(asset)
        self._drafts.show(asset)
        self.preview.show_asset(
            PreviewAsset(
                data,
                content_of(asset_type, kind),
                asset_id=asset_id,
                type_label=record_type_label(asset),
                draft=draft,
            )
        )

    def _on_selection_changed(self) -> None:
        """Preview the selected asset, in place of the one on show."""
        self._drafts.keep(self.preview.modified_document())
        asset = self.table.current_record()
        if not asset:
            self._clear_preview()
            return

        # The splitter snaps open on the first selection only
        was_hidden = self.preview_panel.isHidden()
        self.preview_panel.show()
        if was_hidden:
            QTimer.singleShot(0, self._auto_snap_splitter)

        self.table.picked = asset_key(asset)
        try:
            self._set_preview_title(asset['id'], asset)
        except RuntimeError:
            with contextlib.suppress(RuntimeError):
                self.preview.title_label.setText(tr('ui.cache.cache_viewer.preview'))

        try:
            self._preview_selected_asset(asset, asset['type'], asset['id'])
        except (
            AttributeError,
            EOFError,
            ImportError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            self.preview.show_text(tr('cache.preview.asset_error', error=exc))

    def _show_context_menu(self, position: QPoint) -> None:
        """Offer what can be done with the selected assets."""
        assets = self._selected_assets()
        if not assets:
            return
        edited = len(assets) == 1 and self._draft(assets[0]) is not None
        handlers = MenuHandlers(
            replace=self._add_selected_to_replacer,
            replace_with=self._add_latest_as_replace_with,
            export=lambda export_format: self._export_selection(assets, export_format),
            copy_column=self._copy_column,
            copy_creator=self._copy_creator_info,
            copy_converted=lambda: self._exporter.copy_converted(assets[0]),
            open_creator=self._open_creator_in_browser,
            export_game_dump=lambda: self._exporter.export_game_dump(self.table.selected()),
            convert_rig=lambda rig: self._exporter.convert_animation_rig(assets[0], rig),
            delete=self._delete_selected,
        )
        menu = asset_menu(
            self,
            formats=self._exporter.exports.formats(assets, edited=edited),
            proxy_enabled=self._proxy_features_enabled(),
            retarget=self._retarget(assets),
            handlers=handlers,
        )
        menu.exec(self.table.viewport().mapToGlobal(position))

        # Its actions hold the selected assets
        menu.deleteLater()

    def _retarget(self, assets: Sequence[AssetRecord]) -> Rig | None:
        """The rig a lone selected animation can be converted to, or None."""
        if len(assets) != 1 or assets[0]['type'] != AssetType.Animation:
            return None
        try:
            data = self.cache_manager.get_asset(assets[0]['id'], assets[0]['type'])
        except OSError:
            return None
        return other_rig(animation.detect_rig(data)) if data else None

    def _export_selection(self, assets: Sequence[AssetRecord], export_format: ExportFormat) -> None:
        """Export the selected assets in a format chosen from the menu."""
        if export_format is ExportFormat.SLOT_KTX2:
            self._exporter.export_texture_packs(assets)
            return
        if export_format not in MODIFIED_FORMATS:
            self._exporter.export_as(assets, export_format)
            return

        # An edited document is exported as the structure viewer has it
        document = self._draft(assets[0])
        if document is None:
            QMessageBox.warning(
                self,
                tr('ui.cache.cache_viewer.no_changes'),
                tr('ui.cache.cache_viewer.the_selected_asset_has_no_in_memory'),
            )
            return
        self._exporter.export_modified(assets[0], export_format, document)

    def _copy_column(self, column: Column) -> None:
        """Copy a column of the selected rows, a line each."""
        values = [
            item.text()
            for index in self.table.selectionModel().selectedRows()
            if (item := self.table.item(index.row(), column)) is not None
        ]
        if values:
            QApplication.clipboard().setText('\n'.join(values))
            log_buffer.log('Scraper', f'Copied {format_count(values, "value")} to clipboard')

    def _copy_creator_info(self, field: CreatorField) -> None:
        """Copy the creator name or ID of each selected asset that has one, a line each."""
        values: list[str] = []
        for asset in self._selected_assets():
            info = self._asset_info.get(asset['id'])
            if not info:
                continue
            if field is CreatorField.NAME:
                value = info.get('creator_name') or ''
            else:
                value = str(info.get('creator_id') or '')
            if value:
                values.append(value)
        if values:
            QApplication.clipboard().setText('\n'.join(values))
            label = 'creator ID' if field is CreatorField.ID else 'creator name'
            log_buffer.log('Scraper', f'Copied {format_count(values, label)} to clipboard')

    def _open_creator_in_browser(self) -> None:
        """Open the Roblox page of each selected asset's creator, once each."""
        urls: dict[str, None] = {}
        for asset in self._selected_assets():
            info = self._asset_info.get(asset['id'])
            url = creator_page_url(info) if info else None
            if url:
                urls[url] = None
        opened = 0
        for url in urls:
            try:
                webbrowser.open(url)
            except OSError, webbrowser.Error:
                log_buffer.log('Scraper', f'Failed to open creator page {url} in browser')
            else:
                opened += 1
        if opened:
            log_buffer.log('Scraper', f'Opened {format_count(opened, "creator page")} in browser')

    def _draft(self, asset: AssetRecord) -> Document | None:
        """An asset's edited document, keeping the edits on show first."""
        self._drafts.keep(self.preview.modified_document())
        showing = self._drafts.showing
        draft = self._drafts.get(asset)

        # Edits of an asset the cache has replaced are no longer kept
        if showing and not self._drafts.showing:
            self.preview.rbxm_viewer.set_dirty(dirty=False)
        return draft

    def _add_selected_to_replacer(self) -> None:
        """Add selected asset IDs to replacer."""
        asset_ids = [asset['id'] for asset in self._selected_assets()]
        if not asset_ids:
            return

        replacer_tab = self.replacer_tab
        if replacer_tab:
            # Add to existing IDs if there are any
            current_text = replacer_tab.replace_entry.text().strip()
            if current_text:
                new_text = current_text + ', ' + ', '.join(asset_ids)
            else:
                new_text = ', '.join(asset_ids)
            replacer_tab.replace_entry.setText(new_text)

            log_buffer.log('Scraper', f'Added {format_count(asset_ids, "asset ID")} to replacer')
            QMessageBox.information(
                self,
                tr('ui.cache.cache_viewer.added_to_replacer'),
                tr(
                    'ui.cache.cache_viewer.added_value_to_replacer_value_value',
                    value0=tr_count(asset_ids, 'count.asset_id.one', 'count.asset_id.other'),
                    value1=', '.join(asset_ids[:5]),
                    value2='...' if len(asset_ids) > 5 else '',
                ),
            )
        else:
            # Fallback: copy to clipboard without a replacer tab

            clipboard = QApplication.clipboard()
            clipboard.setText(', '.join(asset_ids))

            log_buffer.log('Scraper', f'Copied {format_count(asset_ids, "asset ID")} to clipboard')
            QMessageBox.information(
                self,
                tr('ui.cache.cache_viewer.copied_to_clipboard'),
                tr(
                    'ui.cache.cache_viewer.copied_value_to_clipboard_value_value',
                    value0=tr_count(asset_ids, 'count.asset_id.one', 'count.asset_id.other'),
                    value1=', '.join(asset_ids[:5]),
                    value2='...' if len(asset_ids) > 5 else '',
                ),
            )

    def _add_latest_as_replace_with(self) -> None:
        """Send the latest selected asset ID to the Replace With field."""
        asset = self.table.current_record()
        if asset is None:
            return
        asset_id = asset['id']

        replacer_tab = self.replacer_tab
        if replacer_tab:
            replacer_tab.replacement_entry.setText(asset_id)
            log_buffer.log('Scraper', f'Set Replace With to asset ID {asset_id}')
            QMessageBox.information(
                self,
                tr('ui.cache.cache_viewer.replace_with_set'),
                tr('ui.cache.cache_viewer.replace_with_set_to_asset_id_value', value0=asset_id),
            )
        else:
            QApplication.clipboard().setText(asset_id)
            log_buffer.log(
                'Scraper',
                f'Copied asset ID {asset_id} to clipboard (no replacer tab found)',
            )
            QMessageBox.information(
                self,
                tr('ui.cache.cache_viewer.copied_to_clipboard'),
                tr('ui.cache.cache_viewer.copied_asset_id_value_to_clipboard', value0=asset_id),
            )

    def _stop_preview(self) -> None:
        """Stop current preview and hide button."""
        self._clear_preview()
        self.stop_preview_btn.hide()

    def _clear_preview(self) -> None:
        """Stop any preview, hide the panel and clear the selection."""
        self._drafts.keep(self.preview.modified_document())
        self._previewed = None
        self.preview.clear()
        self.preview_panel.hide()
        self.table.picked = None
        self.table.clearSelection()
        self.table.selectionModel().clearCurrentIndex()
        self._drafts.hide()

    def _swap_to_rbxm_view(self) -> None:
        """Show the structure of the animation or solid model on show."""
        self.preview.show_structure()

    # Load Asset dialog

    def _show_blacklist_dialog(self) -> None:
        """Edit the asset IDs left out of the table."""
        dialog = BlacklistDialog(self._blacklisted_ids, self)
        dialog.applied.connect(self._apply_blacklist)
        dialog.exec()
        dialog.deleteLater()

    def _apply_blacklist(self, ids: list[str]) -> None:
        """Leave these asset IDs out of the table."""
        self._blacklisted_ids = set(ids)
        if self._settings is not None:
            self._settings.scraper_blacklist = ids
        self._refresh_assets()

    def _show_load_asset_dialog(self) -> None:
        """Download assets from Roblox by their IDs, without blocking the rest of the app."""

        # One dialog at a time, so two loads never write the same assets at once
        for dialog in self.findChildren(LoadAssetsDialog):
            if dialog.isVisible():
                dialog.raise_()
                dialog.activateWindow()
                return
        dialog = LoadAssetsDialog(self.cache_manager, self.cache_scraper, self)
        dialog.loaded.connect(self._on_assets_loaded)
        dialog.show()

    def _on_assets_loaded(self, metadata: dict[str, web.AssetMetadata]) -> None:
        """List the loaded assets, with the names and creators Roblox gave for them."""
        self._names.remember(metadata)
        self._refresh_assets()
        self.table.show_resolved(metadata)
