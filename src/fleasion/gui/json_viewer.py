"""JSON tree viewer widget."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, ClassVar, Protocol, override
from urllib.parse import urlsplit

from PySide6.QtCore import QItemSelectionModel, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
lazy import requests
lazy from PySide6.QtGui import QCloseEvent

from fleasion.cache.preview.content import PreviewAsset
from fleasion.cache.preview.texture_pack import FetchedTexture, recent_downloads
from fleasion.gui.json_tree_view import JsonTreeView
from fleasion.localization import tr, tr_count
from fleasion.utils.roblox.hosts import is_roblox_host
from fleasion.widgets.json_tree_model import JsonNode, JsonTreeModel
from fleasion.widgets.preview.panel import PreviewPanel
from fleasion.widgets.spacing import GAP, PANEL_MARGINS
from fleasion.widgets.text import style_text
lazy from fleasion.utils.formats.json_types import JsonValue
lazy from fleasion.utils.roblox import auth as roblox_auth, web

if TYPE_CHECKING:
    from fleasion.config.settings import Settings


type ImportValue = int | str
type ImportIdsCallback = Callable[[list[ImportValue]], object]
type ImportReplacementCallback = Callable[[ImportValue], object]
type TreeSearchSnapshot = list[tuple[JsonNode, str]]


class _JsonScraper(Protocol):
    """The cache scraper, which fetches assets and Roblox URLs the way the game client does."""

    def fetch_asset_with_place_id_retry(
        self, asset_id: str, *, extra_headers: dict[str, str] | None = None
    ) -> tuple[bytes | None, int | None]: ...

    def https_get(
        self,
        hostname: str,
        path: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> bytes | None: ...


def _coerce_import_value(value: object) -> ImportValue | None:
    """Return a safe replacer value without truncating JSON metadata floats."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


class JsonSearchWorker(QThread):
    """Worker thread for searching a snapshot of the tree's rows."""

    results_ready = Signal(list)  # List[JsonNode]
    progress = Signal(int, int)  # Current, total

    def __init__(self, snapshot: TreeSearchSnapshot, query: str) -> None:
        super().__init__()
        self.snapshot = snapshot
        self.query = query.lower().strip()
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        """Search snapshot text without touching live Qt tree items."""
        if not self.query or self._stop_requested:
            return

        matches: list[JsonNode] = []
        total_items = len(self.snapshot)
        batch_size = 50

        for processed, (node, text) in enumerate(self.snapshot, start=1):
            if self._stop_requested:
                return
            if self.query in text:
                matches.append(node)
            if processed % batch_size == 0:
                self.progress.emit(processed, total_items)

        if not self._stop_requested:
            self.progress.emit(total_items, total_items)
            self.results_ready.emit(matches)


class AssetFetcher:
    """Downloads what a JSON value names: an asset by its ID, or a URL."""

    # Set once the proxy's scraper is ready; the JSON viewer has no reference to it
    scraper: ClassVar[_JsonScraper | None] = None

    @classmethod
    def set_scraper(cls, scraper: _JsonScraper) -> None:
        """Download through the proxy's scraper from now on."""
        cls.scraper = scraper

    @classmethod
    def fetch(cls, value: ImportValue) -> bytes:
        """Download an asset ID or URL; raises OSError saying why it failed."""
        text = str(value).strip()
        try:
            data = cls._fetch(value, text)
        except requests.RequestException as exc:
            raise OSError(tr('json.preview.fetch_failed', error=exc)) from exc
        if isinstance(data, str):
            raise OSError(tr('json.preview.fetch_failed', error=data))
        return data

    @classmethod
    def _fetch(cls, value: ImportValue, text: str) -> bytes | str:
        """The downloaded bytes, or the reason there are none."""
        if isinstance(value, int) or text.lstrip('-').isdigit():
            data, status = web.download_asset(
                text, cookie=roblox_auth.get_roblosecurity(), scraper=cls.scraper
            )
            if data:
                return data
            if status == 404:
                return tr('json.fetch.asset_not_found')
            if status == 403:
                return tr('json.fetch.asset_private')
            return tr('json.fetch.no_data')
        if not text.startswith(('http://', 'https://')):
            return tr('json.fetch.cannot_fetch', value=value)
        return cls._fetch_url(text) or tr('json.fetch.no_data')

    @classmethod
    def _fetch_url(cls, url: str) -> bytes | None:
        """What a URL serves, or None if it fails."""
        # Only Roblox itself is sent the cookie, as the URL can come from anyone's JSON
        parsed = urlsplit(url)
        hostname = parsed.hostname
        if hostname is None or not is_roblox_host(hostname):
            return cls._get(url)

        # Roblox URLs are fetched signed in, through the scraper when there is one
        path = (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
        cookie_headers = web.cookie_headers(roblox_auth.get_roblosecurity())
        if cls.scraper is not None:
            return cls.scraper.https_get(hostname, path, extra_headers=cookie_headers)

        # Requests can read another host from the original URL than the one checked
        return cls._get(f'https://{hostname}{path}', cookie_headers)

    @staticmethod
    def _get(url: str, extra_headers: dict[str, str] | None = None) -> bytes | None:
        """What a URL serves, fetched without the scraper, or None if it fails."""
        headers = {'User-Agent': 'Roblox/WinInet', **(extra_headers or {})}
        response = requests.get(url, headers=headers, timeout=15)
        return response.content if response.status_code == 200 else None


def _fetched_texture(map_id: str) -> FetchedTexture:
    """A texture pack's map, downloaded lately or now."""
    return FetchedTexture(recent_downloads.get(map_id, lambda: AssetFetcher.fetch(map_id)))


class JsonTreeViewer(QDialog):
    """JSON tree viewer dialog."""

    def __init__(  # ruff: ignore[too-many-positional-parameters]
        self,
        parent: QWidget | None,
        data: JsonValue,
        filename: str,
        on_import_ids: ImportIdsCallback,
        on_import_replacement: ImportReplacementCallback,
        settings: Settings | None = None,
        *,
        show_preview_title: bool = False,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._show_preview_title = show_preview_title
        self.setWindowTitle(tr('ui.gui.json_viewer.json_value', value0=filename))
        self.resize(1200, 650)

        # Set window flags to allow minimize/maximize
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )

        self.model = JsonTreeModel(data, self)
        self.on_import_ids = on_import_ids
        self.on_import_replacement = on_import_replacement

        # Search worker
        self._search_worker: JsonSearchWorker | None = None
        self._search_matches: list[JsonNode] = []
        self._current_match_index: int = 0

        # The value on show, so selecting it again keeps its preview
        self._previewing_value: ImportValue | None = None

        self._setup_ui()

    def _setup_ui(self) -> None:
        """Setup the UI."""
        layout = QVBoxLayout()
        layout.setContentsMargins(*PANEL_MARGINS)

        # Search debounce timer
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.timeout.connect(self._do_search)

        # Splitter: left (search + tree) | right (preview)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # ---- Left panel ----
        left_widget = QWidget()
        left_layout = QVBoxLayout()
        left_layout.setContentsMargins(0, 0, 0, 0)

        # Search bar
        search_layout = QHBoxLayout()
        search_layout.addWidget(QLabel(tr('ui.gui.json_viewer.search')))
        self.search_input = QLineEdit()
        self.search_input.textChanged.connect(self._on_search_text_changed)
        search_layout.addWidget(self.search_input)

        # Navigation buttons for cycling through matches
        self.prev_match_btn = QPushButton(tr('ui.gui.json_viewer.text'))
        self.prev_match_btn.setFixedWidth(30)
        self.prev_match_btn.setToolTip(tr('ui.gui.json_viewer.previous_match'))
        self.prev_match_btn.clicked.connect(self._cycle_to_prev_match)
        self.prev_match_btn.setEnabled(False)
        search_layout.addWidget(self.prev_match_btn)

        self.next_match_btn = QPushButton(tr('ui.gui.json_viewer.text_2'))
        self.next_match_btn.setFixedWidth(30)
        self.next_match_btn.setToolTip(tr('ui.gui.json_viewer.next_match'))
        self.next_match_btn.clicked.connect(self._cycle_to_next_match)
        self.next_match_btn.setEnabled(False)
        search_layout.addWidget(self.next_match_btn)

        clear_btn = QPushButton(tr('ui.gui.json_viewer.clear'))
        clear_btn.clicked.connect(self.search_input.clear)
        search_layout.addWidget(clear_btn)

        expand_btn = QPushButton(tr('ui.gui.json_viewer.expand_all'))
        expand_btn.clicked.connect(self._expand_all)
        search_layout.addWidget(expand_btn)

        collapse_btn = QPushButton(tr('ui.gui.json_viewer.collapse_all'))
        collapse_btn.clicked.connect(self._collapse_all)
        search_layout.addWidget(collapse_btn)

        left_layout.addLayout(search_layout)

        # Search progress label
        self.search_progress_label = QLabel('')
        style_text(self.search_progress_label, tone='muted', pixel_size=11)
        self.search_progress_label.hide()
        left_layout.addWidget(self.search_progress_label)

        # Tree view
        self.tree = JsonTreeView(self.model)
        self.tree.selectionModel().selectionChanged.connect(self._on_selection_change)
        left_layout.addWidget(self.tree)

        left_widget.setLayout(left_layout)
        self.splitter.addWidget(left_widget)

        # ---- Right panel (preview) ----
        self.preview_panel = self._create_preview_panel()
        self.preview_panel.hide()
        self.splitter.addWidget(self.preview_panel)

        self.splitter.setSizes([550, 550])
        layout.addWidget(self.splitter, stretch=1)

        # Import buttons
        btn_layout = QHBoxLayout()
        btn_layout.addWidget(QLabel(tr('ui.gui.json_viewer.import_selected_as')))

        ids_btn = QPushButton(tr('ui.gui.json_viewer.ids_to_replace'))
        ids_btn.clicked.connect(self._import_as_replace_ids)
        btn_layout.addWidget(ids_btn)

        repl_btn = QPushButton(tr('ui.gui.json_viewer.replacement_id'))
        repl_btn.clicked.connect(self._import_as_replacement)
        btn_layout.addWidget(repl_btn)

        btn_layout.addStretch()

        self.match_label = QLabel('')
        style_text(self.match_label, tone='muted', pixel_size=11)
        btn_layout.addWidget(self.match_label)

        btn_layout.addSpacing(8)

        self.selection_label = QLabel(
            tr(
                'ui.gui.json_viewer.selected_value',
                value0=tr_count(0, 'count.value.one', 'count.value.other'),
            )
        )
        self.selection_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        btn_layout.addWidget(self.selection_label)

        layout.addLayout(btn_layout)

        self.setLayout(layout)

    @staticmethod
    def _is_link_or_path(value: str) -> bool:
        """Check if a string is a link or file path."""
        value = value.strip()
        # Check for URLs
        if value.startswith(('http://', 'https://', 'ftp://', 'file://')):
            return True
        # Check for absolute paths (Unix and Windows)
        if value.startswith('/') or (len(value) > 2 and value[1] == ':'):
            return True
        # Check for relative paths with directory separators
        return bool('/' in value or '\\' in value)

    def _get_selected_values(self) -> list[int | str]:
        """Get numeric values and links/file paths from selected items."""
        selected = (self.model.node_at(index) for index in self.tree.selectedIndexes())

        values: list[int | str] = []
        for leaf in self.model.leaves(selected):
            val = leaf.value
            # JSON floats are metadata surprisingly often (animation Length,
            # EndTime, playback rates, and so on).  int(1.25) silently turning
            # into asset ID 1 caused a config selected from a parent node to
            # target every Image request, so accept only values that were
            # actually encoded as integers.
            coerced = _coerce_import_value(val)
            if coerced is not None:
                values.append(coerced)
            elif isinstance(val, str) and self._is_link_or_path(val):
                values.append(val)
        return values

    def _on_selection_change(self) -> None:
        """Handle selection change and trigger asset preview."""
        vals = self._get_selected_values()
        self.selection_label.setText(
            tr(
                'ui.gui.json_viewer.selected_value',
                value0=tr_count(vals, 'count.value.one', 'count.value.other'),
            )
        )

        # Only preview when exactly one leaf value is selected
        if len(vals) == 1:
            self._preview_value(vals[0])
        else:
            self._stop_preview()

    # Preview panel creation

    def _create_preview_panel(self) -> QWidget:
        """Create the right-side preview panel, with its stop and structure buttons."""
        self.preview = PreviewPanel(
            placeholder=tr('ui.gui.json_viewer.select_a_single_asset_id_or_url'),
            settings=self._settings,
            texture_source=_fetched_texture,
            show_title=self._show_preview_title,
        )
        self.stop_preview_btn = QPushButton(tr('ui.gui.json_viewer.stop_preview'))
        self.stop_preview_btn.clicked.connect(self._stop_preview)
        self.stop_preview_btn.hide()
        self.preview.shown.connect(self.stop_preview_btn.show)

        # Animations and solid models can also show the document holding them
        self.rbxm_view_btn = QPushButton(tr('ui.gui.json_viewer.swap_to_rbxm_view'))
        self.rbxm_view_btn.clicked.connect(self.preview.show_structure)
        self.rbxm_view_btn.hide()
        self.preview.structure_available.connect(self.rbxm_view_btn.setVisible)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(4)
        controls.addWidget(self.stop_preview_btn)
        controls.addWidget(self.rbxm_view_btn)
        controls.addStretch()

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        layout.addWidget(self.preview, stretch=1)
        layout.addLayout(controls)
        return panel

    # Preview orchestration

    def _preview_value(self, val: ImportValue) -> None:
        """Download and preview a selected asset ID (int) or URL (str)."""
        if val == self._previewing_value:
            return
        self._previewing_value = val
        self.preview_panel.show()
        display = str(val)
        if len(display) > 60:
            display = display[:57] + '...'
        self.preview.title_label.setText(tr('ui.gui.json_viewer.preview_value', value0=display))
        self.preview.load(lambda: PreviewAsset(AssetFetcher.fetch(val), None, asset_id=str(val)))

    # Preview utilities

    def _stop_preview(self) -> None:
        """Stop the current preview and hide the preview panel."""
        self.preview.clear()
        self.preview_panel.hide()
        self.stop_preview_btn.hide()
        self._previewing_value = None

    def _stop_search_worker(self) -> None:
        worker = self._search_worker
        if worker is None:
            return
        worker.stop()
        worker.wait()
        worker.deleteLater()
        self._search_worker = None

    def _shut_down(self) -> None:
        """Stop the search, the preview and its jobs, before the dialog goes away."""
        self._search_debounce.stop()
        self._stop_search_worker()
        self._stop_preview()
        self.preview.shutdown()

    @override
    def done(self, result: int, /) -> None:
        """Shut down on every way out, as Escape closes the dialog without a close event."""
        self._shut_down()
        super().done(result)

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        """Handle dialog close - cleanup all resources including audio."""
        self._shut_down()
        super().closeEvent(event)

    def _on_search_text_changed(self) -> None:
        """Handle search text change with debounce."""
        self._stop_search_worker()

        # Reset matches when search text changes
        self._search_matches = []
        self._current_match_index = 0
        self.match_label.setText('')
        # Disable navigation buttons until search completes
        self.prev_match_btn.setEnabled(False)
        self.next_match_btn.setEnabled(False)
        self._search_debounce.stop()
        self._search_debounce.start(400)  # 400ms debounce

    def _do_search(self) -> None:
        """Execute the actual search after debounce using worker thread."""
        query = self.search_input.text().strip()

        # Clear search if empty
        if not query:
            self.tree.clearSelection()
            self.search_progress_label.hide()
            self.match_label.setText('')
            self._search_matches = []
            self._current_match_index = 0
            return

        self._stop_search_worker()

        # The worker only receives nodes and their text, never the Qt model
        snapshot = self.model.search_snapshot()

        # Always use worker thread to prevent UI freezing
        self.search_progress_label.setText(tr('ui.gui.json_viewer.searching'))
        self.search_progress_label.show()

        self._search_worker = JsonSearchWorker(snapshot, query)
        self._search_worker.results_ready.connect(self._on_search_complete)
        self._search_worker.progress.connect(self._on_search_progress)
        self._search_worker.finished.connect(self._on_search_finished)
        self._search_worker.start()

    def _on_search_progress(self, current: int, total: int) -> None:
        """Handle search progress update."""
        if total > 0:
            percent = int((current / total) * 100)
            self.search_progress_label.setText(
                tr(
                    'ui.gui.json_viewer.searching_value_value_value',
                    value0=percent,
                    value1=current,
                    value2=total,
                )
            )

    def _on_search_complete(self, matches: list[JsonNode]) -> None:
        """Show the worker's matches, selecting the first."""
        # A stopped worker may have sent its matches already
        if self.sender() is not self._search_worker:
            return

        # Store matches for cycling
        self._search_matches = matches
        self._current_match_index = 0

        # Enable/disable navigation buttons based on match count
        has_matches = len(matches) > 1
        self.prev_match_btn.setEnabled(has_matches)
        self.next_match_btn.setEnabled(has_matches)

        # Disable updates during selection
        self.tree.setUpdatesEnabled(False)

        try:
            # Clear selection
            self.tree.clearSelection()

            if matches:
                self._expand_parents(matches)
                # Select only first match
                self._select_node(matches[0])

            # Update labels
            self.search_progress_label.hide()
            if len(matches) > 1:
                self.match_label.setText(
                    tr('ui.gui.json_viewer.match_1_value_use_to_navigate', value0=len(matches))
                )
            elif len(matches) == 1:
                self.match_label.setText(tr('ui.gui.json_viewer.found_1_match'))
            else:
                self.match_label.setText(tr('ui.gui.json_viewer.no_matches_found'))

        finally:
            self.tree.setUpdatesEnabled(True)

    def _on_search_finished(self) -> None:
        """Handle search worker finished."""
        worker = self._search_worker
        if worker is not None and not worker.isRunning():
            worker.deleteLater()
            self._search_worker = None

    def _cycle_to_next_match(self) -> None:
        """Cycle to next search match."""
        if not self._search_matches or len(self._search_matches) <= 1:
            return

        # Move to next match (wrap around)
        self._current_match_index = (self._current_match_index + 1) % len(self._search_matches)
        self._select_current_match()

    def _cycle_to_prev_match(self) -> None:
        """Cycle to previous search match."""
        if not self._search_matches or len(self._search_matches) <= 1:
            return

        # Move to previous match (wrap around)
        self._current_match_index = (self._current_match_index - 1) % len(self._search_matches)
        self._select_current_match()

    def _expand_parents(self, nodes: list[JsonNode]) -> None:
        """Expand everything above the nodes."""
        # With a layout pending, Qt only records each expansion instead of moving every row below it
        self.tree.scheduleDelayedItemsLayout()
        expanded: set[int] = set()
        for node in nodes:
            parent = node.parent
            while parent is not None and id(parent) not in expanded:
                expanded.add(id(parent))
                self.tree.expand(self.model.index_of(parent))
                parent = parent.parent

    def _select_node(self, node: JsonNode) -> None:
        """Select only this node and scroll to it."""
        index = self.model.index_of(node)
        self.tree.selectionModel().select(index, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        self.tree.scrollTo(index)

    def _select_current_match(self) -> None:
        """Select and scroll to the current match, updating the indicator."""
        self._select_node(self._search_matches[self._current_match_index])

        # Update match indicator with current position
        self.match_label.setText(
            tr(
                'ui.gui.json_viewer.match_value_value_use_to_navigate',
                value0=self._current_match_index + 1,
                value1=len(self._search_matches),
            )
        )

    def _expand_all(self) -> None:
        """Expand all items."""
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.expandAll()
        finally:
            self.tree.setUpdatesEnabled(True)

    def _collapse_all(self) -> None:
        """Collapse all items."""
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.collapseAll()
        finally:
            self.tree.setUpdatesEnabled(True)

    def _show_replacer_notification(self, title: str, message: str) -> None:
        """Show the replacer success popup unless it is disabled in settings."""
        if self._settings is not None and not self._settings.show_replacer_notifications:
            return

        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setWindowTitle(title)
        dialog.setText(message)
        dialog.setInformativeText(tr('ui.gui.json_viewer.you_can_turn_this_off_in_settings'))
        dialog.setMinimumWidth(640)
        dialog.setStyleSheet(
            'QLabel#qt_msgbox_informativelabel { color: palette(window-text); font-size: 7pt; }'
        )
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.exec()
        dialog.deleteLater()

    def _maybe_close_after_replace(self) -> None:
        if self._settings is None or self._settings.close_viewer_on_replace:
            self.close()

    def _import_as_replace_ids(self) -> None:
        """Import selected values as IDs to replace."""
        vals = self._get_selected_values()
        if vals:
            self.on_import_ids(vals)
            all_asset_ids = all(isinstance(v, int) for v in vals)
            preview = f'{", ".join(str(v) for v in vals[:5])}{"..." if len(vals) > 5 else ""}'
            if all_asset_ids:
                message = tr(
                    'json.replacer.added_one_asset_id'
                    if len(vals) == 1
                    else 'json.replacer.added_asset_ids',
                    count=len(vals),
                    preview=preview,
                )
            else:
                message = tr(
                    'json.replacer.added_one_value'
                    if len(vals) == 1
                    else 'json.replacer.added_values',
                    count=len(vals),
                    preview=preview,
                )
            self._show_replacer_notification(
                tr('json.replacer.added_title'),
                message,
            )
            self._maybe_close_after_replace()
        else:
            QMessageBox.information(
                self,
                tr('ui.gui.json_viewer.info'),
                tr('ui.gui.json_viewer.no_valid_values_selected_numeric_or_links'),
            )

    def _import_as_replacement(self) -> None:
        """Import selected value as replacement ID."""
        vals = self._get_selected_values()
        if not vals:
            QMessageBox.information(
                self,
                tr('ui.gui.json_viewer.info'),
                tr('ui.gui.json_viewer.no_valid_values_selected_numeric_or_links'),
            )
            return
        if len(vals) > 1:
            reply = QMessageBox.question(
                self,
                tr('ui.gui.json_viewer.multiple_values'),
                tr('ui.gui.json_viewer.only_the_first_value_value_will_be', value0=vals[0]),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        selected_value = vals[0]
        self.on_import_replacement(selected_value)
        if isinstance(selected_value, int):
            result_text = tr('json.replacer.replace_with_asset_id', value=selected_value)
        else:
            result_text = tr('json.replacer.replace_with_value', value=selected_value)
        self._show_replacer_notification(tr('json.replacer.replace_with_title'), result_text)
        self._maybe_close_after_replace()
