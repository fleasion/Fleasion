"""The cache viewer tab: the table of cached assets, its actions, and the preview of the selected one."""

from __future__ import annotations

import contextlib
import shutil
import sys
import tempfile
import webbrowser
from functools import partial
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    cast,
    override,
)

from PySide6.QtCore import (
    QPoint,
    QSignalBlocker,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QCursor,
    QResizeEvent,
    QScreen,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
lazy from libfleasion.animation import Rig
lazy from libfleasion.asset import classify

from fleasion.cache.asset_content import AssetContent, content_of, payload_override
from fleasion.cache.asset_type_filter import CategoryFilterPopup
from fleasion.cache.cache_manager import CacheManager, entry_content
from fleasion.cache.export_formats import ExportFormat
from fleasion.cache.preview.panel import PreviewAsset, PreviewPanel, format_size
from fleasion.localization import tr, tr_count
from fleasion.utils import format_count, log_buffer, open_folder
from fleasion.utils.formats.json_types import JsonValue
from fleasion.utils.qt.gui_work import GuiWork
from fleasion.utils.roblox.asset_types import AssetType
from fleasion.widgets.spacing import GAP, page_content_margins
from fleasion.widgets.tab_footer import TabFooter
lazy from fleasion.gui import glass
lazy from fleasion.gui.delete_cache import ClearCacheButton
lazy from fleasion.gui.theme import ThemeManager
lazy from fleasion.utils.roblox import web
lazy from libfleasion import animation

from .clipboard import CopyError, converted_file, copy_file
from .columns import (
    ALL_SEARCH_COL_KEYS,
    COL_TOGGLE_WIDTH,
    DATA_COLUMNS,
    DEFAULT_SEARCH_COL_KEYS,
    DEFAULT_WIDTHS,
    HIDDEN_BY_DEFAULT,
    Column,
    ColumnFilterPopup,
    ColumnVisibilityMenu,
    scraper_columns,
    search_columns,
)
from .context_menu import (
    MODIFIED_FORMATS,
    CreatorField,
    MenuHandlers,
    asset_menu,
    export_formats,
    other_rig,
)
from .dialogs import BlacklistDialog, LoadAssetsDialog
from .export import Exporter
from .loader import cached_texture
from .names import NameResolver
from .records import (
    AssetRecord,
    AssetTypeFilter,
    CacheScraperSource,
    CacheViewerConfig,
    ConstrainablePopup,
    NumericSortItem,
    RbxmDraft,
    ResolvedAssetInfo,
    asset_type_display_name,
    asset_type_label,
    creator_page_url,
    format_table_timestamp,
    matches_search,
    record_type_label,
    safe_filename,
    set_tray_cache_scraper_enabled,
)
from .workers import (
    DeleteWorkerThread,
    SearchWorkerThread,
    TypeProbeKey,
    TypeProbeResult,
    TypeProbeWorker,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Sequence

    from fleasion.cache.preview.rbxm_preview import PreviewDocument
    from fleasion.gui.replacer_config import ReplacerConfigWindow


class CacheViewerTab(QWidget):
    """Tab for viewing and managing cached Roblox assets."""

    # Signals used to marshal background work back onto the GUI thread.
    initial_population_finished = Signal()

    def __init__(
        self,
        cache_manager: CacheManager,
        cache_scraper: CacheScraperSource | None = None,
        parent: QWidget | None = None,
        config_manager: CacheViewerConfig | None = None,
        *,
        defer_setup: bool = False,
        show_preview_title: bool = False,
    ) -> None:
        super().__init__(parent)
        self._show_preview_title = show_preview_title
        self.replacer_window: ReplacerConfigWindow | None = None
        self.cache_manager = cache_manager
        self.cache_scraper = cache_scraper
        self.config_manager = config_manager
        self._active_filters: set[AssetTypeFilter] = set()
        self._active_search_cols: set[str] = self._load_search_cols()
        self._last_asset_count = 0  # Track for change detection
        self._selected_asset_id: str | None = None  # Track selected asset by ID
        self._show_names = config_manager.show_names if config_manager is not None else True
        self._show_creator_id = (
            config_manager.show_creator_id if config_manager is not None else False
        )

        # The resolver keeps what is known of each asset, with its table row
        self._names = NameResolver(cache_manager, enabled=lambda: self._show_names, parent=self)
        self._asset_info = self._names.asset_info
        self._exporter = Exporter(self, cache_manager, self._resolved_name)
        self._shutting_down = False
        self._ui_ready = False
        self._page_content_layout: QVBoxLayout | None = None

        ThemeManager.events().changed.connect(self._update_page_margins)
        self._initial_population = True
        self.initial_population_ready = False
        self._table_population = GuiWork(self)
        self._table_population.finished.connect(self._finish_initial_population)
        self.destroyed.connect(self._names.request_stop)

        # OPTIMIZATION: Cache asset_id -> row mapping for O(1) lookups instead of O(n) linear search
        # Updated whenever table structure changes (populate, sort). Validates on read for thread-safety.
        self._asset_row_cache: dict[str, int] = {}
        self._modified_rbxm_drafts: dict[tuple[str, object], RbxmDraft] = {}
        self._rbxm_preview_asset_key: tuple[str, object] | None = None
        self._rbxm_preview_cached_at = ''

        # Search worker thread
        self._search_worker: SearchWorkerThread | None = None
        self._pending_search_text: str = ''
        self._is_searching: bool = False

        # Delete worker thread
        self._delete_worker: DeleteWorkerThread | None = None

        self._is_deleting: bool = False

        # Type correction is lazy: only rows near the viewport are probed.
        # Include the cache hash in each key so a replaced payload is checked
        # again even when its asset ID and type stay the same.
        self._type_probe_pending: dict[TypeProbeKey, TypeProbeKey] = {}
        self._type_probe_inflight: set[TypeProbeKey] = set()
        self._type_probe_checked: set[TypeProbeKey] = set()
        self._type_probe_worker: TypeProbeWorker | None = None

        # Blacklisted asset IDs (excluded from table)
        if config_manager is not None:
            self._blacklisted_ids: set[str] = set(config_manager.scraper_blacklist)
            if self._blacklisted_ids:
                log_buffer.log(
                    'Scraper',
                    f'Loaded blacklist: {format_count(self._blacklisted_ids, "ID")} active — {", ".join(sorted(self._blacklisted_ids, key=lambda x: int(x) if x.isdigit() else 0))}',
                )
        else:
            self._blacklisted_ids: set[str] = set()

        # Column visibility - loaded from config, validated, then applied
        self._col_visibility: dict[str, bool] = self._load_col_visibility()
        # Column widths (pixels) - None means "use default"
        self._col_widths: dict[str, int | None] = self._load_col_widths()
        # The counter column starts at its narrowest width and widens to fit the rows
        self._col_toggle_width: int = COL_TOGGLE_WIDTH
        # Currently active sort column (logical index). Defaults to Cached At.
        self._sort_col_idx: int = Column.CACHED_AT
        self._sort_order: Qt.SortOrder = Qt.SortOrder.DescendingOrder
        # Guard against re-entrant sort-indicator resets when blocking col-0 sort
        self._in_sort_guard: bool = False
        # Reference to the shared non-closing visibility menu (created lazily)
        self._col_visibility_menu: ColumnVisibilityMenu | None = None
        # Guard: prevent re-entrant column resize saves during programmatic resizes
        self._resizing_cols: bool = False

        if not defer_setup:
            for _ in self.build_ui():
                pass

    def build_ui(self) -> Generator[None]:
        yield from self._build_ui()
        self._ui_ready = True
        self.table.horizontalHeader().sectionResized.connect(self._on_column_resized)
        self.set_proxy_features_enabled(self._proxy_features_enabled())
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._check_for_updates)
        self._refresh_timer.start(3000)  # Check every 3 seconds

        # Search debounce timer (longer delay to batch rapid keystrokes)
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.timeout.connect(self._do_search)

        # Filter debounce timer
        self._filter_debounce = QTimer(self)
        self._filter_debounce.setSingleShot(True)
        self._filter_debounce.timeout.connect(self._refresh_assets)

        self._type_probe_debounce = QTimer(self)
        self._type_probe_debounce.setSingleShot(True)
        self._type_probe_debounce.timeout.connect(self._queue_visible_type_probes)

        # Load persisted resolved names from index
        self._names.load_persisted()

        # Connect background-thread signals to GUI-thread slots.
        self._names.resolved.connect(self._sync_visible_rows_with_asset_info)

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
        for timer in (
            self._refresh_timer,
            self._search_debounce,
            self._filter_debounce,
            self._type_probe_debounce,
        ):
            timer.stop()

        self.preview.shutdown()
        for dialog in self.findChildren(LoadAssetsDialog):
            dialog.close()
        for attr in ('_search_worker', '_delete_worker', '_type_probe_worker'):
            worker = cast('QThread | None', getattr(self, attr, None))
            if worker is None:
                continue
            stop = getattr(worker, 'stop', None)
            if callable(stop):
                stop()
            worker.wait()
            worker.deleteLater()
            setattr(self, attr, None)
        self._names.stop()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        """Stop background workers before the tab is destroyed."""
        self.shutdown()
        super().closeEvent(event)

    # Column visibility / width helpers

    def _default_col_visibility(self) -> dict[str, bool]:
        return {column.key: column not in HIDDEN_BY_DEFAULT for column in DATA_COLUMNS}

    def _load_col_visibility(self) -> dict[str, bool]:
        """Load column visibility from config. Fall back to defaults, validate."""
        defaults = self._default_col_visibility()
        if self.config_manager is None:
            return defaults
        saved = cast(
            'dict[str, object]', self.config_manager.settings.get('scraper_column_visibility', {})
        )
        merged = {**defaults, **{k: bool(v) for k, v in saved.items() if k in defaults}}
        # Validate: at least one visible
        if not any(merged.values()):
            # All off - fall back to Hash/Name only (per spec)
            merged = {column.key: False for column in DATA_COLUMNS}
            merged[Column.HASH_NAME.key] = True

        return merged

    def _load_col_widths(self) -> dict[str, int | None]:
        """Load saved column widths from config."""
        defaults: dict[str, int | None] = {column.key: None for column in DATA_COLUMNS}
        if self.config_manager is None:
            return defaults
        saved = cast(
            'dict[str, object]', self.config_manager.settings.get('scraper_column_widths', {})
        )
        merged: dict[str, int | None] = {}
        for column in DATA_COLUMNS:
            w = saved.get(column.key)
            merged[column.key] = int(w) if isinstance(w, (int, float)) and w > 0 else None
        return merged

    def _recalc_toggle_width(self, total_rows: int | None = None) -> None:
        """Recalculate and apply the minimal width for the counter column so numeric
        row counters never get truncated. Uses the table font metrics and
        applies a small padding for spacing.
        """
        try:
            self._apply_toggle_width(total_rows)
        except RuntimeError, TypeError, ValueError:
            # Fall back silently to the legacy constant on Qt/type errors.
            self._col_toggle_width = COL_TOGGLE_WIDTH
            with contextlib.suppress(RuntimeError):
                self.table.setColumnWidth(Column.COUNTER, COL_TOGGLE_WIDTH)

    def _apply_toggle_width(self, total_rows: int | None) -> None:
        if total_rows is None:
            total_rows = self.table.rowCount()
        total_rows = max(1, int(total_rows))
        fm = self.table.fontMetrics()
        padding = 10 if sys.platform == 'darwin' else 7
        width = max(
            COL_TOGGLE_WIDTH,
            fm.horizontalAdvance(str(total_rows)) + padding,
            fm.horizontalAdvance('▼') + padding,
        )
        self._col_toggle_width = int(width)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(Column.COUNTER, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(Column.COUNTER, self._col_toggle_width)

    def _renumber_counters(self) -> None:
        """Renumber the left-most counter column so it shows 1..N in the
        current visible order. This should be called after any sort or
        when the visible ordering changes.
        """
        # Block signals to avoid spurious selection/changed events
        signal_blocker = QSignalBlocker(self.table)
        with contextlib.suppress(Exception):
            row_count = self.table.rowCount()
            for r in range(row_count):
                old = self.table.item(r, Column.COUNTER)
                flags = old.flags() if old is not None else Qt.ItemFlag.ItemIsEnabled
                align = old.textAlignment() if old is not None else Qt.AlignmentFlag.AlignCenter
                new = NumericSortItem(r, str(r + 1))
                new.setFlags(flags)
                new.setTextAlignment(align)
                self.table.setItem(r, Column.COUNTER, new)
        del signal_blocker

        # OPTIMIZATION: Update row cache after sort completes so next sync uses fresh positions
        self._update_asset_row_cache()

    def _save_col_settings(self) -> None:
        """Persist column visibility and widths to config."""
        if self.config_manager is None:
            return
        self.config_manager.settings['scraper_column_visibility'] = dict(self._col_visibility)
        self.config_manager.settings['scraper_column_widths'] = dict(self._col_widths)
        self.config_manager.save()

    def _apply_column_visibility(self, initial: bool = False) -> None:
        """Show/hide table data columns and update resize modes.

        The counter column is always visible and Fixed, and never touched here.
        The last *visible* data column (index ≥ 1) gets Stretch so it fills the
        remaining table width with no seam on its right edge.  Every other visible
        data column is Interactive so the user can drag its seam.

        If the currently active sort column is hidden, reset the sort to
        'Cached At'.
        """
        header = self.table.horizontalHeader()

        # Find which data column will be last visible.
        visible_columns = [
            column for column in DATA_COLUMNS if self._col_visibility.get(column.key, True)
        ]
        last_visible = visible_columns[-1] if visible_columns else None

        for column in DATA_COLUMNS:
            visible = column in visible_columns
            header.setSectionHidden(column, not visible)
            if visible:
                if column is last_visible:
                    header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
                else:
                    header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)

        # If sort column just became hidden, reset to Cached At.
        sort_column = Column(self._sort_col_idx) if self._sort_col_idx in Column else None
        if (
            sort_column is not None
            and sort_column is not Column.COUNTER
            and not self._col_visibility.get(sort_column.key, True)
        ):
            self._sort_col_idx = Column.CACHED_AT
            self._sort_order: Qt.SortOrder = Qt.SortOrder.DescendingOrder
            self.table.sortByColumn(self._sort_col_idx, Qt.SortOrder.DescendingOrder)

        if not initial:
            self._save_col_settings()
            QTimer.singleShot(0, self._auto_snap_splitter)

    # Column-visibility menu helpers

    def _get_or_create_col_menu(self) -> ColumnVisibilityMenu:
        """Return (and lazily create) the shared ColumnVisibilityMenu."""
        if self._col_visibility_menu is None:
            self._col_visibility_menu = ColumnVisibilityMenu(self._col_visibility, self)
            self._col_visibility_menu.visibility_changed.connect(self._on_col_visibility_changed)
        else:
            # Keep it in sync with any external changes
            self._col_visibility_menu.update_from(self._col_visibility)
        return self._col_visibility_menu

    def _on_header_section_clicked(self, logical_index: int) -> None:
        """Open the visibility menu when the counter column's ▼ header is clicked."""
        if logical_index == Column.COUNTER:
            menu = self._get_or_create_col_menu()
            # Position below the ▼ header section
            header = self.table.horizontalHeader()
            x = header.sectionPosition(Column.COUNTER)
            pos = header.mapToGlobal(header.rect().bottomLeft())
            pos.setX(pos.x() + x)
            menu.exec(pos)

    def _show_col_visibility_from_header(self, _pos: QPoint) -> None:
        """Right-click on any header section: open menu at cursor."""
        menu = self._get_or_create_col_menu()
        menu.exec(QCursor.pos())

    def _on_col_visibility_changed(self, new_visibility: dict[str, bool]) -> None:
        """Called when the user toggles a column in the visibility menu."""
        self._col_visibility = new_visibility
        self._apply_column_visibility()

    # Column resize tracking

    def _on_sort_indicator_changed(self, logical_index: int, order: Qt.SortOrder) -> None:
        """Block sorting by the counter column; track the sort column for all others."""
        if self._in_sort_guard:
            return
        if logical_index == Column.COUNTER:
            # The counter column holds the toggle — restore the previous sort immediately
            self._in_sort_guard = True
            self.table.sortByColumn(self._sort_col_idx, self._sort_order)
            self._in_sort_guard = False
            return
        self._sort_col_idx = logical_index
        self._sort_order = order
        # After the internal Qt sort completes (this signal fires before
        # Qt performs the actual sort), renumber the left-most counter
        # column so it always shows 1..N in the current visible order.
        QTimer.singleShot(0, self._renumber_counters)
        QTimer.singleShot(0, self._schedule_visible_type_probes)

    def _on_column_resized(self, logical_index: int, _old_size: int, new_size: int) -> None:
        """Save user-dragged column widths to config."""
        if self._resizing_cols:
            return
        # The counter is Fixed and the last visible column Stretch, so neither is persisted
        if logical_index == Column.COUNTER:
            return
        header = self.table.horizontalHeader()
        if header.sectionResizeMode(logical_index) == QHeaderView.ResizeMode.Stretch:
            return
        self._col_widths[Column(logical_index).key] = new_size
        self._save_col_settings()
        QTimer.singleShot(0, self._auto_snap_splitter)

    # Splitter auto-snap

    def _auto_snap_splitter(self) -> None:
        """Resize the splitter so the preview gets as much space as possible.

        The counter column is Fixed, at least COL_TOGGLE_WIDTH wide.
        The vertical header is hidden, as the counter column numbers the rows.
        The last visible data column is always Stretch; we use only its header
        label minimum width when computing table_min so that an over-wide
        user session doesn't prevent the preview from opening at the right size.
        """
        if self.preview_panel.isHidden():
            return

        total = self.splitter.width()
        if total <= 0:
            return

        header = self.table.horizontalHeader()

        # The last visible data column stretches
        visible_columns = [column for column in DATA_COLUMNS if not header.isSectionHidden(column)]
        last_visible = visible_columns[-1] if visible_columns else None

        # The counter column is always visible, at its fixed width
        col_w = self._col_toggle_width

        for column in visible_columns:
            if column is not last_visible:
                col_w += self.table.columnWidth(column)
            elif column is Column.URL:
                # A URL fills any width, so only its header label counts
                fm = header.fontMetrics()
                label = scraper_columns()[column - 1][1]
                col_w += fm.horizontalAdvance(label) + 24
            else:
                col_w += self.table.sizeHintForColumn(column) + 20

        sb_margin = self.table.verticalScrollBar().sizeHint().width() + 4
        table_min = col_w + sb_margin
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

    def _update_page_margins(self) -> None:
        if self._page_content_layout is None:
            return

        self._page_content_layout.setContentsMargins(
            *page_content_margins(glass=glass.theme.active)
        )

    def _build_ui(self) -> Generator[None]:
        """Setup the UI."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        self._page_content_layout = content_layout
        self._update_page_margins()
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

        # Don't refresh here - wait for the queued refresh after persisted names are loaded
        # self._refresh_assets()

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

        sep1 = QLabel(tr('ui.cache.cache_viewer.text'))
        filter_layout.addWidget(sep1)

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

        # Position the popup relative to the filter button, keeping it on the
        # same monitor.  The critical rule: NEVER pass a coordinate that is
        # outside the button's screen geometry to QMenu.exec() — Qt interprets
        # an off-screen position as "find nearest available space", which may
        # jump to a completely different monitor.
        #
        # Strategy:
        #   1. Get the screen the button lives on.
        #   2. Force-size the popup so sizeHint() is accurate.
        #   3. Prefer below the button; flip above if it overflows bottom.
        #   4. Clamp X so the right edge stays within the screen.
        #   5. If neither above nor below fits, pin to bottom of screen on same monitor.
        # Force layout so sizeHint reflects real dimensions
        self.popup.adjustSize()

        btn_rect = self.filter_btn.rect()
        btn_bottom = self.filter_btn.mapToGlobal(btn_rect.bottomLeft())
        btn_top = self.filter_btn.mapToGlobal(btn_rect.topLeft())

        screen = cast('QScreen | None', self.filter_btn.screen())
        if screen is None:
            app = cast('QApplication | None', QApplication.instance())
            if app is not None:
                screen = app.screenAt(btn_bottom)

        if screen is None:
            # No screen info — just show below and trust Qt
            self.popup.exec(btn_bottom)
            return

        sg = screen.availableGeometry()
        cast('ConstrainablePopup', self.popup).constrain_to_available_geometry(sg, btn_bottom.y())
        ph = self.popup.sizeHint().height()
        pw = self.popup.sizeHint().width()

        # X: left-align with button, clamp so right edge stays on screen
        x = btn_bottom.x()
        if x + pw > sg.right():
            x = sg.right() - pw
        x = max(x, sg.left())

        # Y: below preferred; flip above if it overflows the bottom of this screen
        if btn_bottom.y() + ph <= sg.bottom():
            y = btn_bottom.y()
        elif btn_top.y() - ph >= sg.top():
            y = btn_top.y() - ph
        else:
            # Neither fits fully — pin to screen bottom so popup is on correct monitor
            y = sg.bottom() - ph
            y = max(y, sg.top())

        self.popup.exec(QPoint(x, y))

    def _on_filters_changed(self, filters: set[AssetTypeFilter]) -> None:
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

        self._filter_debounce.start(300)

    # Search columns picker

    def _load_search_cols(self) -> set[str]:
        if self.config_manager is None:
            return set(DEFAULT_SEARCH_COL_KEYS)
        saved = self.config_manager.settings.get('scraper_search_columns', None)
        if saved is None:
            return set(DEFAULT_SEARCH_COL_KEYS)
        saved_columns = cast('Collection[object]', saved)
        valid = {k for k in saved_columns if isinstance(k, str) and k in ALL_SEARCH_COL_KEYS}
        return valid or set(DEFAULT_SEARCH_COL_KEYS)

    def _save_search_cols(self) -> None:
        if self.config_manager is None:
            return
        self.config_manager.settings['scraper_search_columns'] = list[JsonValue](
            sorted(self._active_search_cols)
        )
        self.config_manager.save()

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

        self._col_popup.adjustSize()
        btn = self.search_col_btn
        btn_rect = btn.rect()
        btn_bottom = btn.mapToGlobal(btn_rect.bottomLeft())
        btn_top = btn.mapToGlobal(btn_rect.topLeft())

        screen = cast('QScreen | None', btn.screen())
        if screen is None:
            self._col_popup.exec(btn_bottom)
            return

        sg = screen.availableGeometry()
        ph = self._col_popup.sizeHint().height()
        pw = self._col_popup.sizeHint().width()

        x = btn_bottom.x()
        if x + pw > sg.right():
            x = sg.right() - pw
        x = max(x, sg.left())

        if btn_bottom.y() + ph <= sg.bottom():
            y = btn_bottom.y()
        elif btn_top.y() - ph >= sg.top():
            y = btn_top.y() - ph
        else:
            y = max(sg.bottom() - ph, sg.top())

        self._col_popup.exec(QPoint(x, y))

    def _on_search_cols_changed(self, cols: set[str]) -> None:
        self._active_search_cols = cols
        self._update_search_col_btn()
        self._save_search_cols()
        self._search_debounce.start(300)

    def _create_table(self, parent_layout: QVBoxLayout) -> None:
        """Create asset table."""
        self.table = QTableWidget()
        self.table.setObjectName('ScraperAssetsTable')
        self.table.setColumnCount(len(Column))
        self.table.setHorizontalHeaderLabels(
            ['▼'] + [label for _key, label, _vis, _width in scraper_columns()]
        )

        header = self.table.horizontalHeader()

        # The counter column is Fixed, never sorted and never resized by the user
        header.setSectionResizeMode(Column.COUNTER, QHeaderView.ResizeMode.Fixed)
        # Use dynamic width based on number of rows so the numeric counter never
        # gets truncated. The actual width will be recalculated when rows are
        # populated via `_recalc_toggle_width`.
        self.table.setColumnWidth(Column.COUNTER, self._col_toggle_width)

        # Apply saved (or default) widths for data columns
        self._resizing_cols = True
        for column in DATA_COLUMNS:
            w = self._col_widths.get(column.key) or DEFAULT_WIDTHS[column]
            self.table.setColumnWidth(column, w)
        self._resizing_cols = False

        # Apply visibility + resize modes for data columns (last visible → Stretch)
        self._apply_column_visibility(initial=True)

        # Hide the native row-number vertical header, as the counter column numbers the rows
        self.table.verticalHeader().hide()

        # Intercept clicks on the counter column to open the visibility menu
        # sortIndicatorChanged fires before Qt's internal sort call, so we can
        # restore the previous sort inside the guard without a visible flicker.
        header.sortIndicatorChanged.connect(self._on_sort_indicator_changed)
        # sectionClicked: open the menu when the counter column is clicked
        header.sectionClicked.connect(self._on_header_section_clicked)

        # Right-click on any header section also opens the visibility menu
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_col_visibility_from_header)

        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.currentItemChanged.connect(self._on_selection_changed)
        self.table.verticalScrollBar().valueChanged.connect(self._schedule_visible_type_probes)
        # Prevent the counter column from ever becoming the current item.
        # If Qt lands on it (e.g. during keyboard nav), silently redirect focus
        # to the Hash/Name column of the same row so there is one selection anchor.
        self.table.currentCellChanged.connect(self._redirect_counter_focus)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

        parent_layout.addWidget(self.table)

    def _create_preview_panel(self) -> PreviewPanel:
        """Create the panel previewing the selected asset."""
        self.preview = PreviewPanel(
            placeholder=tr('ui.cache.cache_viewer.select_an_asset_to_preview'),
            settings=self.config_manager,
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

        delete_db_btn = QPushButton(tr('ui.cache.cache_viewer.delete_db'))
        delete_db_btn.clicked.connect(self._clear_cache)
        actions_layout.addWidget(delete_db_btn)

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

    def _check_for_updates(self) -> None:
        """Check if cache has new assets and update stats only."""
        with contextlib.suppress(Exception):
            stats = cast('dict[str, int]', self.cache_manager.get_cache_stats())
            total_assets = stats['total_assets']
            total_size = format_size(stats['total_size'])
            self.stats_total_label.setText(
                tr('ui.cache.cache_viewer.total_value_assets', value0=total_assets)
            )
            self.stats_size_label.setText(tr('ui.cache.cache_viewer.size_value', value0=total_size))

            # Only refresh table if asset count changed
            if total_assets != self._last_asset_count:
                self._last_asset_count = total_assets
                self._refresh_assets()

    def _refresh_assets(self) -> None:
        """Refresh the asset list using search worker for all searches."""
        if self._shutting_down:
            return
        # Stop any existing search
        if self._search_worker is not None:
            self._search_worker.stop()
            self._search_worker.quit()
            self._search_worker.wait()
            self._search_worker = None

        # Get search text
        search_text = self.search_box.text().strip()

        # Get filter type
        filter_types = self._active_filters

        # Get assets
        assets = cast(
            'list[AssetRecord]',
            self.cache_manager.list_assets(filter_types),
        )

        # Apply blacklist filter
        if self._blacklisted_ids:
            assets = [a for a in assets if a['id'] not in self._blacklisted_ids]

        # Ensure all assets have _asset_info entries so the background name
        # resolver can discover and resolve them even when a search filter
        # hides them from the table.
        for a in assets:
            aid = a['id']
            if aid not in self._asset_info:
                self._asset_info[aid] = {
                    'hash': a.get('hash', ''),
                    'resolved_name': None,
                    'creator_id': None,
                    'creator_name': None,
                    'creator_type': None,
                    'created_at': a.get('resolved_created_at'),
                    'updated_at': a.get('resolved_updated_at'),
                    'row': None,
                }

        # Spread the initial table population across GUI event-loop turns
        if not search_text:
            if self._initial_population:
                self._initial_population = False
                self._table_population.start(self._populate_table_steps(assets))
            else:
                self._populate_table(assets)
            return

        # Always use worker thread for searches to prevent UI freezing
        self._is_searching = True
        self._search_worker = SearchWorkerThread(
            assets, search_text, self._asset_info, self._active_search_cols
        )
        self._search_worker.results_ready.connect(self._on_search_complete)
        self._search_worker.finished.connect(self._on_search_finished)
        self._search_worker.start()

    def _finish_initial_population(self) -> None:
        if not self.initial_population_ready:
            self.initial_population_ready = True
            self.initial_population_finished.emit()

    def _populate_table(self, assets: list[AssetRecord]) -> None:
        """Replace results, cancelling any unfinished startup population."""
        if self._shutting_down:
            return
        self._table_population.cancel()
        for _ in self._populate_table_steps(assets):
            pass
        self._finish_initial_population()

    def _populate_table_steps(self, assets: list[AssetRecord]) -> Generator[None]:
        """Populate rows in small batches while other tabs and input advance."""
        # Save scroll anchor
        # Capture the asset_id of the row at the top of the visible viewport
        # so we can scroll back to it after rebuilding the table.
        # This prevents the "user teleportation" bug where inserting new rows
        # resets or jumps the scroll position unexpectedly.
        anchor_asset_id: str | None = None
        vsb = self.table.verticalScrollBar()
        saved_scroll = vsb.value()
        top_index = self.table.indexAt(self.table.viewport().rect().topLeft())
        if top_index.isValid():
            top_row = top_index.row()
            id_item_ = self.table.item(top_row, Column.HASH_NAME)
            if id_item_ is not None:
                raw_asset_data = id_item_.data(Qt.ItemDataRole.UserRole)
                if isinstance(raw_asset_data, dict):
                    asset_data = cast('AssetRecord', raw_asset_data)
                    anchor_asset_id = asset_data.get('id')

        # Disable updates while populating (major performance boost)
        signal_blocker = QSignalBlocker(self.table)
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)

        # Track row to restore selection
        row_to_select: int | None = None

        try:
            # Clear old item memory in C++ before allocating new rows
            self.table.clearContents()
            self.table.setRowCount(0)

            # Update table and publish a plain-Python row count for the background
            # name resolver; it must never query QTableWidget from its worker thread.
            self.table.setRowCount(len(assets))
            self._names.visible_rows = len(assets)

            # Recalculate toggle column width to fit the largest row number
            # without truncation.
            self._recalc_toggle_width(len(assets))

            for row, asset in enumerate(assets):
                asset_id = asset['id']
                hash_val = asset.get('hash', '')

                # Track if this is the previously selected asset
                if self._selected_asset_id and asset_id == self._selected_asset_id:
                    row_to_select = row

                # Initialize or update asset info tracking
                if asset_id not in self._asset_info:
                    self._asset_info[asset_id] = {
                        'hash': hash_val,
                        'resolved_name': None,
                        'creator_id': None,
                        'creator_name': None,
                        'creator_type': None,
                        'created_at': asset.get('resolved_created_at'),
                        'updated_at': asset.get('resolved_updated_at'),
                        'row': row,
                    }
                else:
                    self._asset_info[asset_id]['row'] = row
                    if (
                        self._asset_info[asset_id].get('created_at') is None
                        and asset.get('resolved_created_at') is not None
                    ):
                        self._asset_info[asset_id]['created_at'] = asset.get('resolved_created_at')
                    if (
                        self._asset_info[asset_id].get('updated_at') is None
                        and asset.get('resolved_updated_at') is not None
                    ):
                        self._asset_info[asset_id]['updated_at'] = asset.get('resolved_updated_at')

                # Row counter (1-based), not selectable, centred
                counter_item = NumericSortItem(row, str(row + 1))
                counter_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                # Enabled but NOT selectable and NOT focusable - prevents the counter
                # column from acting as an independent selection anchor when using
                # keyboard navigation, which caused the double-selection UI bug.
                counter_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemNeverHasChildren)
                self.table.setItem(row, Column.COUNTER, counter_item)

                # Hash/Name, which also carries the asset UserRole payload
                info = self._asset_info[asset_id]
                resolved_name = info.get('resolved_name')
                display_val = resolved_name if self._show_names and resolved_name else hash_val
                name_item = QTableWidgetItem(display_val)
                name_item.setData(Qt.ItemDataRole.UserRole, asset)
                self.table.setItem(row, Column.HASH_NAME, name_item)

                # Creator
                creator_item = QTableWidgetItem(self._creator_display(info))
                self.table.setItem(row, Column.CREATOR, creator_item)

                # Asset ID
                id_item = QTableWidgetItem(asset_id)
                self.table.setItem(row, Column.ASSET_ID, id_item)

                # Type
                # Use persisted metadata only while building the table. Payload
                # correction is lazy and runs for rows near the viewport.
                type_name = record_type_label(asset)
                fm = self.table.fontMetrics()
                max_w = max(100, int(self.width() * 0.15))
                elided_type = fm.elidedText(type_name, Qt.TextElideMode.ElideRight, max_w)
                type_item = QTableWidgetItem(elided_type)
                if elided_type != type_name:
                    type_item.setToolTip(type_name)
                self.table.setItem(row, Column.TYPE, type_item)

                # Size
                # For TexturePack show the combined on-disk slot KTX2 sizes so the
                # user sees the real texture data footprint, not the tiny XML size.
                size = asset.get('raw_size', asset.get('size', 0))
                if asset['type'] == AssetType.TexturePack:
                    with contextlib.suppress(Exception):
                        pack_files = self.cache_manager.get_texturepack_slot_pack_paths(asset_id)
                        if pack_files:
                            tp_slot_size = sum(f.stat().st_size for f in pack_files)
                        else:
                            tp_slot_size = sum(
                                self.cache_manager.get_texturepack_slot_path(asset_id, slot)
                                .stat()
                                .st_size
                                for slot in (0, 1, 2)
                                if self.cache_manager.get_texturepack_slot_path(
                                    asset_id, slot
                                ).exists()
                            )
                        if tp_slot_size > 0:
                            size = tp_slot_size
                size_str = format_size(size)
                size_item = NumericSortItem(size, size_str)
                self.table.setItem(row, Column.SIZE, size_item)

                # Cached At
                cached_at = format_table_timestamp(asset.get('cached_at'))
                cached_item = QTableWidgetItem(cached_at)
                self.table.setItem(row, Column.CACHED_AT, cached_item)

                # Updated At
                updated_at = format_table_timestamp(
                    info.get('updated_at') or asset.get('resolved_updated_at')
                )
                updated_item = QTableWidgetItem(updated_at)
                self.table.setItem(row, Column.UPDATED_AT, updated_item)

                # Created At
                created_at = format_table_timestamp(
                    info.get('created_at') or asset.get('resolved_created_at')
                )
                created_item = QTableWidgetItem(created_at)
                self.table.setItem(row, Column.CREATED_AT, created_item)

                # URL
                url = asset.get('url', '')
                url_item = QTableWidgetItem(url)
                self.table.setItem(row, Column.URL, url_item)
                if row % 32 == 31:
                    yield

        finally:
            # Re-enable updates
            del signal_blocker
            self.table.setUpdatesEnabled(True)
            self.table.setSortingEnabled(True)

        # Ensure counters reflect the visible ordering (in case a sort
        # operation occurred while populating). Defer to the event loop
        # so any pending sort completes first.
        QTimer.singleShot(0, self._renumber_counters)

        # Restore selection if the asset still exists
        if row_to_select is not None:
            with QSignalBlocker(self.table):
                self.table.selectRow(row_to_select)

        # Restore scroll anchor
        # Rules:
        #   1. If user was at the very top (scroll == 0), stay at the top.
        #      New assets arriving should not push the user away from the top.
        #   2. If user was scrolled down and anchor asset is still visible,
        #      restore it to the top of the viewport.
        #   3. If anchor asset is gone (filter changed), go to top — do NOT
        #      use the saved pixel value which maps to a random row in the new set.
        if saved_scroll == 0:
            # Was at top — stay at top (don't chase anchor, just leave it)
            vsb.setValue(0)
        elif anchor_asset_id is not None:
            new_anchor_row: int | None = None
            for r in range(self.table.rowCount()):
                it = self.table.item(r, Column.HASH_NAME)
                if it is not None:
                    raw_asset_data = it.data(Qt.ItemDataRole.UserRole)
                    if isinstance(raw_asset_data, dict):
                        d = cast('AssetRecord', raw_asset_data)
                    else:
                        d = None
                    if d is not None and d.get('id') == anchor_asset_id:
                        new_anchor_row = r
                        break
            if new_anchor_row is not None:
                self.table.scrollTo(
                    self.table.model().index(new_anchor_row, 0),
                    self.table.ScrollHint.PositionAtTop,
                )
            # else: filter changed, anchor gone — leave at top (row 0)

        # Update stats
        with contextlib.suppress(Exception):
            stats = cast('dict[str, int]', self.cache_manager.get_cache_stats())
            total_assets = stats['total_assets']
            total_size = format_size(stats['total_size'])

            self.stats_total_label.setText(
                tr('ui.cache.cache_viewer.total_value_assets', value0=total_assets)
            )
            self.stats_size_label.setText(tr('ui.cache.cache_viewer.size_value', value0=total_size))

            self._last_asset_count = total_assets

        # OPTIMIZATION: Update row cache after table populate so background thread can use cached lookups
        self._update_asset_row_cache()
        self._schedule_visible_type_probes()

    def _schedule_visible_type_probes(self, *_args: object) -> None:
        """Debounce type correction requests caused by scrolling or sorting."""
        if hasattr(self, '_type_probe_debounce'):
            self._type_probe_debounce.start(60)

    def _queue_visible_type_probes(self) -> None:
        """Queue type checks for the visible rows and a small scroll-ahead buffer."""
        row_count = self.table.rowCount()
        if row_count == 0:
            return

        viewport_height = max(1, self.table.viewport().height())
        top_row = self.table.rowAt(0)
        bottom_row = self.table.rowAt(viewport_height - 1)
        top_row = max(top_row, 0)
        if bottom_row < 0:
            bottom_row = row_count - 1

        visible_rows = max(1, bottom_row - top_row + 1)
        prefetch_rows = max(50, visible_rows * 2)
        start_row = max(0, top_row - prefetch_rows)
        end_row = min(row_count, bottom_row + prefetch_rows + 1)

        for row in range(start_row, end_row):
            name_item = self.table.item(row, Column.HASH_NAME)
            if name_item is None:
                continue

            asset = name_item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(asset, dict):
                continue
            asset_record = cast('AssetRecord', asset)
            if asset_record.get('type') not in {AssetType.Image, AssetType.Decal}:
                continue
            if 'content' in asset_record:
                continue

            asset_id = str(asset_record.get('id', ''))
            if not asset_id:
                continue
            cache_hash = str(asset_record.get('hash', ''))
            key = (asset_id, int(asset_record['type']), cache_hash)
            if key in self._type_probe_checked or key in self._type_probe_inflight:
                continue
            self._type_probe_pending[key] = key

        self._start_next_type_probe()

    def _start_next_type_probe(self) -> None:
        """Start one bounded header-probe batch, leaving later rows queued."""
        if self._type_probe_worker is not None or not self._type_probe_pending:
            return

        keys = list(self._type_probe_pending)[:128]
        for key in keys:
            self._type_probe_pending.pop(key, None)
            self._type_probe_inflight.add(key)

        worker = TypeProbeWorker(self.cache_manager, keys)
        worker.results_ready.connect(self._on_type_probe_results)
        worker.finished.connect(self._on_type_probe_finished)
        self._type_probe_worker = worker
        worker.start()

    def _on_type_probe_results(self, results: list[TypeProbeResult]) -> None:
        """Apply header-probe results and update only rows still in the table."""
        self.table.setUpdatesEnabled(False)
        try:
            for asset_id, asset_type, cache_hash, content in results:
                key = (asset_id, asset_type, cache_hash)
                self._type_probe_inflight.discard(key)
                self._type_probe_checked.add(key)

                if content is None:
                    continue

                current_info = cast(
                    'AssetRecord', self.cache_manager.get_asset_info(asset_id, asset_type) or {}
                )
                if str(current_info.get('hash', '')) != cache_hash:
                    continue

                # Persist the correction once, after the cheap header probe,
                # so future sessions do not need to inspect this payload.
                self.cache_manager.set_content(asset_id, asset_type, content)

                row = self._asset_row_cache.get(asset_id)
                if row is None or row >= self.table.rowCount():
                    continue

                name_item = self.table.item(row, Column.HASH_NAME)
                asset = name_item.data(Qt.ItemDataRole.UserRole) if name_item else None
                if not isinstance(asset, dict):
                    continue
                asset_record = cast('AssetRecord', asset)
                if (
                    str(asset_record.get('hash', '')) != cache_hash
                    or asset_record.get('type') != asset_type
                ):
                    continue

                self._show_record_content(row, asset_record, content)
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.viewport().update()

    def _on_type_probe_finished(self) -> None:
        """Release the completed worker and continue queued viewport probes."""
        worker = self._type_probe_worker
        self._type_probe_worker = None
        if worker is not None:
            worker.deleteLater()
        self._start_next_type_probe()

    def _toggle_scraper(self, state: int) -> None:
        """Toggle cache scraper on/off."""
        enabled = bool(state)
        owner = self.replacer_window
        if owner is None:
            owner = self.window()
        tray = getattr(owner, '_system_tray', None)
        if tray is not None and set_tray_cache_scraper_enabled(tray, enabled):
            return
        if self.cache_scraper:
            self.cache_scraper.set_enabled(enabled)

    def _proxy_features_enabled(self) -> bool:
        if self.config_manager is None:
            return True
        return bool(getattr(self.config_manager, 'proxy_features_enabled', True))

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
        """Update whether resolved names are displayed in the asset table."""
        self._on_show_names_toggled(enabled)

    def set_show_creator_id(self, enabled: bool) -> None:
        """Update whether creator IDs are displayed in the creator column."""
        self._on_show_creator_id_toggled(enabled)

    def _on_search_text_changed(self) -> None:
        """Handle search text change - debounce to avoid too many searches."""
        self._search_debounce.stop()
        self._search_debounce.start(300)  # 300ms debounce

    def _do_search(self) -> None:
        """Execute the actual search after debounce using worker thread."""
        # Stop any existing search
        if self._search_worker is not None:
            self._search_worker.stop()
            self._search_worker.quit()
            self._search_worker.wait()
            self._search_worker = None

        search_text = self.search_box.text().strip()

        # Get filter type and assets
        filter_types = self._active_filters
        assets = cast(
            'list[AssetRecord]',
            self.cache_manager.list_assets(filter_types),
        )

        # Spread the initial table population across GUI event-loop turns
        if not search_text:
            self._populate_table(assets)
            return

        # Always use worker thread to prevent UI freezing
        self._is_searching = True
        self._search_worker = SearchWorkerThread(
            assets, search_text, self._asset_info, self._active_search_cols
        )
        self._search_worker.results_ready.connect(self._on_search_complete)
        self._search_worker.finished.connect(self._on_search_finished)
        self._search_worker.start()

    def _on_search_complete(self, filtered_assets: list[AssetRecord]) -> None:
        """Handle search results from worker thread."""
        self._populate_table(filtered_assets)

    def _on_search_finished(self) -> None:
        """Handle search worker thread finished."""
        self._is_searching = False
        worker = self._search_worker
        if worker is not None and not worker.isRunning():
            worker.deleteLater()
            self._search_worker = None

    def _on_deletion_complete(self, deleted_count: int, failed_count: int) -> None:
        """Handle deletion completion from worker thread."""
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

    def _on_deletion_finished(self) -> None:
        """Handle deletion worker thread finished."""
        self._is_deleting = False
        worker = self._delete_worker
        if worker is not None and not worker.isRunning():
            worker.deleteLater()
            self._delete_worker = None

    def _creator_display(self, info: ResolvedAssetInfo) -> str:
        """Return the display text for the creator column based on current toggle state."""
        creator_name = info.get('creator_name')
        creator_id = info.get('creator_id')
        if self._show_creator_id:
            if creator_id is not None:
                return str(creator_id)
            return creator_name or ''
        if creator_name is not None:
            return creator_name
        if creator_id is not None:
            return str(creator_id)
        return ''

    def _on_show_creator_id_toggled(self, checked: bool) -> None:
        """Handle Show User ID toggle — refresh the creator column for all rows."""
        self._show_creator_id = checked
        if self.config_manager is not None:
            self.config_manager.show_creator_id = checked
        self.table.setUpdatesEnabled(False)
        try:
            for info in self._asset_info.values():
                row = info.get('row')
                if row is None or row >= self.table.rowCount():
                    continue
                creator_item = self.table.item(row, Column.CREATOR)
                if creator_item:
                    creator_item.setText(self._creator_display(info))
        finally:
            self.table.setUpdatesEnabled(True)

    def _on_show_names_toggled(self, checked: bool) -> None:
        """Handle Show Names toggle."""
        self._show_names = checked
        if self.config_manager is not None:
            self.config_manager.show_names = checked

        # Disable updates for performance
        self.table.setUpdatesEnabled(False)
        try:
            # Update all rows to show either resolved name or hash
            for info in self._asset_info.values():
                row = info.get('row')
                if row is None:
                    continue
                if row >= self.table.rowCount():
                    continue

                resolved_name = info.get('resolved_name')
                display_val = resolved_name if checked and resolved_name else info.get('hash', '')

                item = self.table.item(row, Column.HASH_NAME)
                if item:
                    item.setText(display_val)
        finally:
            # Re-enable updates
            self.table.setUpdatesEnabled(True)

    def _update_asset_row_cache(self) -> None:
        """Update the asset_id->row mapping cache after table structure changes.

        Called after table populate or sort operations. This enables O(1) lookups
        instead of O(n) linear searches in _find_row_for_asset.

        OPTIMIZATION: Caches asset positions so the background name resolver thread
        doesn't have to linearly search the table on every sync.
        """
        self._asset_row_cache.clear()
        for row in range(self.table.rowCount()):
            item = self.table.item(row, Column.HASH_NAME)
            if item:
                asset_data = item.data(Qt.ItemDataRole.UserRole)
                if asset_data:
                    asset_id = asset_data.get('id')
                    if asset_id:
                        self._asset_row_cache[asset_id] = row

    def _find_row_for_asset(self, asset_id: str) -> int | None:
        """Find the actual row index for an asset.

        OPTIMIZATION: Uses cached asset_id->row mapping for O(1) lookup when valid.
        Falls back to linear search (with validation) if cache miss/stale, which also
        updates the cache automatically.

        Args:
            asset_id: The asset ID to find

        Returns:
            The current row index if found, None otherwise
        """
        # Try cache first (O(1) path - common case)
        if asset_id in self._asset_row_cache:
            row = self._asset_row_cache[asset_id]
            # Validate cache is still correct (handles sort/filter invalidation)
            if row < self.table.rowCount():
                item = self.table.item(row, Column.HASH_NAME)
                if item:
                    asset_data = item.data(Qt.ItemDataRole.UserRole)
                    if asset_data and asset_data.get('id') == asset_id:
                        return row  # Cache hit!
            # Cache is stale, fall through to linear search and update

        # Linear search (O(n) path - fallback, also updates cache on hit)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, Column.HASH_NAME)
            if item:
                asset_data = item.data(Qt.ItemDataRole.UserRole)
                if asset_data and asset_data.get('id') == asset_id:
                    self._asset_row_cache[asset_id] = row  # Update cache for next time
                    return row
        return None

    def _sync_visible_rows_with_asset_info(self) -> None:
        """Update visible table rows with resolved names/creators from _asset_info.

        Called after the background name-resolver finishes a batch.

        Performance contract: O(k) where k = number of assets with new data.
        Never falls back to O(n) linear scan — if an asset isn't in
        _asset_row_cache it's simply not in the current view (filtered/sorted
        out) and we skip it.  The cache is always rebuilt by
        _update_asset_row_cache() after every _populate_table call, so a
        cache miss genuinely means "not visible", not "cache stale".
        """
        row_count = self.table.rowCount()
        if row_count == 0:
            return

        self.table.setUpdatesEnabled(False)
        try:
            for asset_id, info in self._asset_info.items():
                # Fast O(1) cache lookup — no linear scan ever.
                row = self._asset_row_cache.get(asset_id)
                if row is None or row >= row_count:
                    continue  # Not in current view; skip.

                # Validate cache is still correct (sort/filter may shift rows).
                # Validation is O(1) — just one item() call.
                item = self.table.item(row, Column.HASH_NAME)
                if not item:
                    continue
                asset_data = item.data(Qt.ItemDataRole.UserRole)
                if not asset_data or asset_data.get('id') != asset_id:
                    # Cache is stale for this asset — skip rather than scan.
                    # It will be corrected on the next _populate_table call.
                    continue

                # Update name column if resolved
                resolved_name = info.get('resolved_name')
                if self._show_names and resolved_name and item.text() != resolved_name:
                    item.setText(resolved_name)

                # Update creator column if resolved
                if info.get('creator_name') is not None or info.get('creator_id') is not None:
                    creator_item = self.table.item(row, Column.CREATOR)
                    if creator_item:
                        desired = self._creator_display(info)
                        if creator_item.text() != desired:
                            creator_item.setText(desired)

                # Update Roblox asset timestamps if resolved
                updated_item = self.table.item(row, Column.UPDATED_AT)
                updated_at = format_table_timestamp(info.get('updated_at'))
                if updated_item and updated_item.text() != updated_at:
                    updated_item.setText(updated_at)
                created_item = self.table.item(row, Column.CREATED_AT)
                created_at = format_table_timestamp(info.get('created_at'))
                if created_item and created_item.text() != created_at:
                    created_item.setText(created_at)
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.viewport().update()

        # If a search is active, re-run it so that assets whose names were
        # just resolved (and now match the query) appear in the results.
        if self.search_box.text().strip():
            self._search_debounce.start(400)

    def _update_row_name(self, asset_id: str, name: str) -> None:
        """Update a single row's name cell (thread-safe via QTimer)."""
        info = self._asset_info.get(asset_id)
        if not info:
            return
        row = info.get('row')
        if row is None or row >= self.table.rowCount():
            return
        # Only update if Show Names is enabled
        if self._show_names:
            item = self.table.item(row, Column.HASH_NAME)
            if item:
                item.setText(name)
                # Force immediate repaint of this row
                self.table.viewport().update()

    def _update_row_creator(
        self, asset_id: str, _creator_id: int | None, _creator_name: str | None
    ) -> None:
        """Update a single row's creator cell (thread-safe via QTimer).

        Args:
            asset_id: The asset ID
            creator_id: The numeric creator ID (for fallback display)
            creator_name: The resolved creator name (preferred display)
        """
        info = self._asset_info.get(asset_id)
        if not info:
            return
        row = info.get('row')
        if row is None or row >= self.table.rowCount():
            return
        item = self.table.item(row, Column.CREATOR)
        if item:
            item.setText(self._creator_display(info))
            # Force immediate repaint of this row
            self.table.viewport().update()

    def _resolved_name(self, asset_id: str) -> str | None:
        """The name Roblox gives an asset, if it resolved."""
        return self._asset_info.get(asset_id, {}).get('resolved_name')

    def _get_selected_asset(self) -> AssetRecord | None:
        """The asset on the current row, or None."""
        current_row = self.table.currentRow()
        if current_row < 0:
            return None
        id_item = self.table.item(current_row, Column.HASH_NAME)
        if not id_item:
            return None
        return cast('AssetRecord | None', id_item.data(Qt.ItemDataRole.UserRole))

    def _selected_named_assets(self) -> list[tuple[str, AssetRecord]]:
        """The name shown for each selected asset, and its record, top to bottom."""
        selected: list[tuple[str, AssetRecord]] = []
        for index in sorted(self.table.selectionModel().selectedRows(), key=lambda i: i.row()):
            item = self.table.item(index.row(), Column.HASH_NAME)
            asset = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if item is not None and isinstance(asset, dict):
                selected.append((item.text() or 'Unknown', cast('AssetRecord', asset)))
        return selected

    def _selected_assets(self) -> list[AssetRecord]:
        """The selected assets, top to bottom."""
        return [asset for _name, asset in self._selected_named_assets()]

    def _export_selected(self) -> None:
        """Export the selected asset to a file the user picks."""
        asset = self._get_selected_asset()
        if not asset:
            QMessageBox.warning(
                self,
                tr('ui.cache.cache_viewer.no_selection'),
                tr('ui.cache.cache_viewer.please_select_an_asset_to_export'),
            )
            return
        self._exporter.export_one(asset)

    def _export_all(self) -> None:
        """Export every asset the filters and search list."""
        assets = cast('list[AssetRecord]', self.cache_manager.list_assets(self._active_filters))
        search_text = self.search_box.text().strip().lower()
        if search_text:
            assets = [
                asset
                for asset in assets
                if matches_search(asset, search_text, self._asset_info.get(asset['id']))
            ]
        self._exporter.export_all(assets)

    def _delete_selected(self) -> None:
        """Delete the selected assets using background worker thread."""
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.warning(
                self,
                tr('ui.cache.cache_viewer.no_selection'),
                tr('ui.cache.cache_viewer.please_select_assets_to_delete'),
            )
            return

        # Collect assets to delete
        assets_to_delete: list[AssetRecord] = []
        for row_index in selected_rows:
            row = row_index.row()
            item = self.table.item(row, Column.HASH_NAME)
            if item:
                asset = item.data(Qt.ItemDataRole.UserRole)
                if asset:
                    assets_to_delete.append(asset)

        if not assets_to_delete:
            return

        # Confirm deletion
        count = len(assets_to_delete)
        reply = QMessageBox.question(
            self,
            tr('ui.cache.cache_viewer.delete_assets'),
            tr(
                'ui.cache.cache_viewer.delete_value',
                value0=tr_count(count, 'count.asset.one', 'count.asset.other'),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )

        if reply == QMessageBox.StandardButton.Yes:
            # Use background worker thread for fast batch deletion
            self._is_deleting = True
            self._delete_worker = DeleteWorkerThread(assets_to_delete, self.cache_manager)
            self._delete_worker.deletion_complete.connect(self._on_deletion_complete)
            self._delete_worker.finished.connect(self._on_deletion_finished)
            self._delete_worker.start()

    def _reset_cache_database(self) -> None:
        """Reset cached files, index state, and in-flight cache work."""
        if hasattr(self, '_type_probe_debounce'):
            self._type_probe_debounce.stop()
        type_probe_worker = self._type_probe_worker
        if type_probe_worker is not None:
            type_probe_worker.stop()
            type_probe_worker.wait()
            self._type_probe_worker = None
        self._type_probe_pending.clear()
        self._type_probe_inflight.clear()
        self._type_probe_checked.clear()

        self.cache_manager.clear_memory_cache()
        if self.cache_scraper:
            reset_scraper = getattr(self.cache_scraper, 'reset_for_cache_clear', None)
            if callable(reset_scraper):
                reset_scraper()
            else:
                self.cache_scraper.clear_tracking()

        cache_dir = self.cache_manager.cache_dir
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
            cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_manager.index = {'assets': {}, 'version': '1.0'}
        self.cache_manager.save_index()
        self._last_asset_count = 0
        self._asset_info.clear()
        self._refresh_assets()
        log_buffer.log('Scraper', 'Database deleted and reset')

    def _clear_cache(self) -> None:
        """Delete the entire cache database and files (old Delete DB functionality)."""
        reply = QMessageBox.question(
            self,
            tr('ui.cache.cache_viewer.delete_database'),
            tr('ui.cache.cache_viewer.this_will_delete_all_cached_assets_and'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self._reset_cache_database()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            QMessageBox.critical(
                self,
                tr('ui.cache.cache_viewer.error'),
                tr('ui.cache.cache_viewer.failed_to_delete_database_value', value0=exc),
            )
            return
        QMessageBox.information(
            self,
            tr('ui.cache.cache_viewer.success'),
            tr('ui.cache.cache_viewer.database_deleted_successfully'),
        )

    def _redirect_counter_focus(
        self, current_row: int, current_col: int, _previous_row: int, _previous_col: int
    ) -> None:
        """If Qt moves focus onto the counter column, immediately redirect it
        to the Hash/Name column of the same row.  This ensures there is always exactly one
        selection anchor and prevents the double-selection / jump bug that occurs
        during keyboard navigation when the counter column is non-selectable.
        """
        if current_col == Column.COUNTER and current_row >= 0:
            with QSignalBlocker(self.table):
                self.table.setCurrentCell(current_row, Column.HASH_NAME)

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
        data = self.cache_manager.get_asset(asset_id, asset_type)
        if not data:
            self.preview.show_text(tr('cache.preview.failed_to_load_asset', asset_id=asset_id))
            return
        kind = classify(data)
        override = payload_override(asset_type, kind)
        if override is not None and entry_content(asset) is not override:
            self.cache_manager.set_content(asset_id, asset_type, override)
            self._show_record_content(self.table.currentRow(), asset, override)

        # An edited structure is kept for its asset until the cache replaces it.
        # The draft on show is saved under its own asset before the key moves on
        draft = self._get_modified_rbxm_draft(asset)
        self._rbxm_preview_asset_key = self._rbxm_asset_key(asset)
        self._rbxm_preview_cached_at = self._rbxm_asset_cached_at(asset)
        self.preview.show_asset(
            PreviewAsset(
                data,
                content_of(asset_type, kind),
                asset_id=asset_id,
                type_label=record_type_label(asset),
                draft=draft,
            )
        )

    def _show_record_content(self, row: int, asset: AssetRecord, content: AssetContent) -> None:
        """Name a listed asset for what its payload holds, in its record and its row."""
        asset['content'] = content.value
        asset['type_name'] = content.type_name or asset['type_name']
        type_item = self.table.item(row, Column.TYPE) if row >= 0 else None
        if type_item is None:
            return
        type_name = asset_type_label(asset['type'], content)
        fm = self.table.fontMetrics()
        max_w = max(100, int(self.width() * 0.15))
        elided_type = fm.elidedText(type_name, Qt.TextElideMode.ElideRight, max_w)
        type_item.setText(elided_type)
        type_item.setToolTip(type_name if elided_type != type_name else '')

    def _on_selection_changed(self) -> None:
        """Preview the selected asset, in place of the one on show."""
        self._remember_current_rbxm_draft()
        asset = self._get_selected_asset()
        if not asset:
            self._selected_asset_id = None
            self._clear_preview()
            return

        # The splitter snaps open on the first selection only
        was_hidden = self.preview_panel.isHidden()
        self.preview_panel.show()
        if was_hidden:
            QTimer.singleShot(0, self._auto_snap_splitter)

        # Track selected asset ID for persistence across refreshes
        self._selected_asset_id = asset['id']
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
        edited = len(assets) == 1 and self._get_modified_rbxm_draft(assets[0]) is not None
        handlers = MenuHandlers(
            replace=self._add_selected_to_replacer,
            replace_with=self._add_latest_as_replace_with,
            export=lambda export_format: self._export_selection(assets, export_format),
            copy_column=self._copy_column,
            copy_creator=self._copy_creator_info,
            copy_converted=self._copy_converted,
            open_creator=self._open_creator_in_browser,
            export_game_dump=lambda: self._exporter.export_game_dump(self._selected_named_assets()),
            convert_rig=lambda rig: self._exporter.convert_animation_rig(assets[0], rig),
            delete=self._delete_selected,
        )
        menu = asset_menu(
            self,
            formats=export_formats(self.cache_manager, assets, edited=edited),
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
        document = self._get_modified_rbxm_draft(assets[0])
        if document is None:
            QMessageBox.warning(
                self,
                tr('ui.cache.cache_viewer.no_changes'),
                tr('ui.cache.cache_viewer.the_selected_asset_has_no_in_memory'),
            )
            return
        self._exporter.export_modified(assets[0], export_format, document, self.preview.rbxm_viewer)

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

    def _copy_converted_impl(self, asset: AssetRecord) -> Path | None:
        asset_id = asset['id']
        asset_type = asset['type']
        data = self.cache_manager.get_asset(asset_id, asset_type)
        if not data:
            QMessageBox.warning(
                self,
                tr('ui.cache.cache_viewer.error'),
                tr('ui.cache.cache_viewer.failed_to_load_asset_value', value0=asset_id),
            )
            return None

        temp_dir = Path(tempfile.gettempdir()) / 'fleasion_clipboard'
        temp_dir.mkdir(exist_ok=True)
        resolved_name = self._asset_info.get(asset_id, {}).get('resolved_name')
        safe_base = safe_filename(resolved_name or asset_id)
        try:
            temp_file = converted_file(self.cache_manager, data, asset_type, temp_dir, safe_base)
        except CopyError as exc:
            QMessageBox.warning(self, tr('ui.cache.cache_viewer.error'), str(exc))
            return None
        if temp_file is None or not temp_file.exists():
            return None
        copy_file(temp_file)
        return temp_file

    def _copy_converted(self) -> None:
        """Copy the selected asset's converted file to the clipboard."""
        selected = self._selected_assets()
        asset = selected[0] if selected else None
        if asset is None:
            return
        try:
            temp_file = self._copy_converted_impl(asset)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            QMessageBox.warning(
                self,
                tr('ui.cache.cache_viewer.error'),
                tr('ui.cache.cache_viewer.copy_error_value', value0=exc),
            )
            return
        if temp_file is None:
            return
        log_buffer.log('Scraper', f'Copied file to clipboard: {temp_file.name}')
        QMessageBox.information(
            self,
            tr('ui.cache.cache_viewer.success'),
            tr(
                'ui.cache.cache_viewer.file_copied_to_clipboard_value_you_can',
                value0=temp_file.name,
            ),
        )

    @staticmethod
    def _rbxm_asset_key(asset: AssetRecord) -> tuple[str, object]:
        return (str(asset.get('id', '')), asset.get('type'))

    @staticmethod
    def _rbxm_asset_cached_at(asset: AssetRecord) -> str:
        return str(asset.get('cached_at') or '')

    def _remember_current_rbxm_draft(self) -> None:
        key = self._rbxm_preview_asset_key
        document = self.preview.modified_document()
        if key is None or document is None:
            return
        self._modified_rbxm_drafts[key] = {
            'cached_at': self._rbxm_preview_cached_at,
            'document': document,
        }

    def _get_modified_rbxm_draft(self, asset: AssetRecord) -> PreviewDocument | None:
        self._remember_current_rbxm_draft()
        key = self._rbxm_asset_key(asset)
        draft = self._modified_rbxm_drafts.get(key)
        if not draft:
            return None
        cached_at = self._rbxm_asset_cached_at(asset)
        if draft.get('cached_at', '') != cached_at:
            self._modified_rbxm_drafts.pop(key, None)
            if key == self._rbxm_preview_asset_key:
                self._rbxm_preview_asset_key = None
                self._rbxm_preview_cached_at = ''
                self.preview.rbxm_viewer.set_dirty(dirty=False)
            return None
        return draft.get('document')

    def _add_selected_to_replacer(self) -> None:
        """Add selected asset IDs to replacer."""
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            return

        asset_ids: list[str] = []
        for row_index in selected_rows:
            row = row_index.row()
            id_item = self.table.item(row, Column.ASSET_ID)
            if id_item:
                asset_ids.append(id_item.text())

        if not asset_ids:
            return

        replacer_window = self.replacer_window
        if replacer_window:
            # Add to existing IDs if there are any
            current_text = replacer_window.replace_entry.text().strip()
            if current_text:
                new_text = current_text + ', ' + ', '.join(asset_ids)
            else:
                new_text = ', '.join(asset_ids)
            replacer_window.replace_entry.setText(new_text)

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
            # Fallback: copy to clipboard if not in replacer window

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
        row = self.table.currentIndex().row()
        if row < 0:
            return

        id_item = self.table.item(row, Column.ASSET_ID)
        if not id_item:
            return
        asset_id = id_item.text()

        replacer_window = self.replacer_window
        if replacer_window:
            replacer_window.replacement_entry.setText(asset_id)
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
                f'Copied asset ID {asset_id} to clipboard (no replacer window found)',
            )
            QMessageBox.information(
                self,
                tr('ui.cache.cache_viewer.copied_to_clipboard'),
                tr('ui.cache.cache_viewer.copied_asset_id_value_to_clipboard', value0=asset_id),
            )

    def _stop_preview(self) -> None:
        """Stop current preview and hide button."""
        self._selected_asset_id = None
        self._clear_preview()
        self.stop_preview_btn.hide()

    def _clear_preview(self) -> None:
        """Stop any preview, hide the panel and clear the selection."""
        self._remember_current_rbxm_draft()
        self.preview.clear()
        self.preview_panel.hide()
        self._selected_asset_id = None
        self.table.clearSelection()
        self.table.setCurrentItem(cast('QTableWidgetItem', None))
        self._rbxm_preview_asset_key = None
        self._rbxm_preview_cached_at = ''

    def _swap_to_rbxm_view(self) -> None:
        """Show the structure of the animation or solid model on show."""
        self.preview.show_structure()

    # Load Asset dialog

    def _show_blacklist_dialog(self) -> None:
        """Edit the asset IDs left out of the table."""
        dialog = BlacklistDialog(self._blacklisted_ids, self)
        dialog.applied.connect(self._apply_blacklist)
        dialog.exec()

    def _apply_blacklist(self, ids: list[str]) -> None:
        """Leave these asset IDs out of the table, hiding their rows in place."""
        self._blacklisted_ids = set(ids)
        if self.config_manager is not None:
            self.config_manager.scraper_blacklist = ids
        for row in range(self.table.rowCount()):
            item = self.table.item(row, Column.HASH_NAME)
            asset = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            asset_id = cast('AssetRecord', asset).get('id') if isinstance(asset, dict) else None
            self.table.setRowHidden(row, asset_id in self._blacklisted_ids)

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
