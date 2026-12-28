"""Proxy tab - live view of traffic seen by the Roblox Env Proxy explicit proxy."""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import Callable
from datetime import UTC, datetime
from http import HTTPMethod
from time import perf_counter
from typing import TYPE_CHECKING, Protocol, cast, override

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QPoint, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QKeySequence,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from fleasion.gui.page_margins import PageMargins
from fleasion.localization import tr
from fleasion.proxy.http.reader import read_body, read_head
from fleasion.proxy.inspection.auto_replace import checked_rule
from fleasion.proxy.inspection.preview import rebuild_edited_message
from fleasion.proxy.types import AutoReplaceType, Direction, InterceptAction, RuleDirection
from fleasion.utils.logging import log_buffer
from fleasion.utils.qt.jobs import Jobs
from fleasion.widgets.spacing import GAP, panel_page_margins
from fleasion.widgets.tab_footer import TabFooter
from fleasion.widgets.table_items import NumericSortItem
from fleasion.widgets.text import style_text

from .compact_combo import CompactCellComboBox
from .preserved_traffic import TRAFFIC_FILE
from .proxy_tab_ui import Ui_Form as Ui_ProxyTab
from .rules_dialog_ui import UiDialog as UiRulesDialog
lazy from . import delete_cache

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fleasion.config.settings import ColumnTable, Layout, Settings
    from fleasion.proxy.inspection.traffic import TrafficInspector
    from fleasion.proxy.types import (
        AutoReplaceRule as _AutoReplaceRule,
        ProxyRequestLogEntry as _TrafficEntry,
    )

type _ShortcutHandler = Callable[[], object]
type _PendingResponseKey = tuple[int, Direction]
type _CompletedResponseKey = tuple[int, bytes | bytearray | None]


def _load_imported_rule_objects(file_path: str) -> list[dict[str, object]]:
    with pathlib.Path(file_path).open(encoding='utf-8') as handle:
        data = cast('object', json.load(handle))
    data_dict = cast('dict[str, object]', data) if isinstance(data, dict) else None
    if data_dict is None:
        imported: object = cast('object', data)
    else:
        imported = cast('object', data_dict.get('rules'))
    if not isinstance(imported, list):
        msg = 'expected a list of rules'
        raise TypeError(msg)
    imported_rules = cast('list[object]', imported)
    return [cast('dict[str, object]', rule) for rule in imported_rules if isinstance(rule, dict)]


class ProxyTrafficSource(Protocol):
    @property
    def inspector(self) -> TrafficInspector: ...

    @property
    def is_running(self) -> bool: ...

    def get_auto_replace_rules(self) -> list[_AutoReplaceRule]: ...

    def set_auto_replace_rules(self, rules: list[_AutoReplaceRule]) -> None: ...

    def get_env_proxy_intercept_match(self) -> str: ...

    def set_env_proxy_intercept_match(self, text: str) -> None: ...

    def get_env_proxy_intercept_all(self) -> bool: ...

    def set_env_proxy_intercept_all(self, enabled: bool) -> None: ...

    def replay_env_proxy_request(self, entry_id: int, edited_text: str | None = None) -> bool: ...


# Stable persistence keys for saved column widths. These intentionally keep the
# pre-localization values; only the displayed headers are translated.
_TABLE_COLUMN_KEYS = ('#', 'Time', 'Method', 'Host', 'Path', 'Status', 'Size', 'ms')
_RULES_TABLE_COLUMN_KEYS = (
    'Enabled',
    'Direction',
    'Type',
    'Match/Path',
    'Replacement',
    'Host filter',
    'Path filter',
)


_PRESERVE_SAVE_INTERVAL_MS = 3000

_PRESERVE_SAVE_IDLE_FACTOR = 50
"""How many times longer than a save took to wait before the next, so a full log isn't
rewritten without pause during a game."""


def _table_headers() -> tuple[str, ...]:
    return (
        tr('proxy.table.number'),
        tr('proxy.table.time'),
        tr('proxy.table.method'),
        tr('proxy.table.host'),
        tr('proxy.table.path'),
        tr('proxy.table.status'),
        tr('proxy.table.size'),
        tr('proxy.table.ms'),
    )


def _direction_options() -> tuple[tuple[str, str], ...]:
    return (
        (tr('proxy.rules.direction.both'), RuleDirection.BOTH),
        (tr('proxy.rules.direction.request'), RuleDirection.REQUEST),
        (tr('proxy.rules.direction.response'), RuleDirection.RESPONSE),
    )


def _type_options() -> tuple[tuple[str, str], ...]:
    return (
        (tr('proxy.rules.type.plain_text'), AutoReplaceType.PLAIN),
        (tr('proxy.rules.type.regex'), AutoReplaceType.REGEX),
        (tr('proxy.rules.type.json_path'), AutoReplaceType.JSON_PATH),
        (tr('proxy.rules.type.query_param'), AutoReplaceType.QUERY_PARAM),
        (tr('proxy.rules.type.header'), AutoReplaceType.HEADER),
    )


def _format_timestamp(value: float | None) -> str:
    if not value:
        return ''
    try:
        return datetime.fromtimestamp(value, tz=UTC).astimezone().strftime('%H:%M:%S.%f')[:-3]
    except OSError, OverflowError, ValueError:
        return ''


def _format_status(entry: _TrafficEntry) -> str:
    status = entry.get('status')
    if status is not None:
        return str(status)
    # Tunneled (non-intercepted) hosts are an opaque TLS pipe to us - we relay
    # bytes without decrypting them, so there's no HTTP status to read off the
    # wire. That's expected, not a dropped/failed request.
    if entry.get('method') == HTTPMethod.CONNECT:
        return 'TUNNEL'
    return '-'


def _format_size(value: float | None) -> str:
    if value is None:
        return ''
    if value == 0:
        return '0 B'
    size = float(value)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{int(size)} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024
    return f'{size:.1f} GB'


def _format_ms(value: float | None) -> str:
    return '' if value is None else f'{value} ms'


def _status_sort_value(entry: _TrafficEntry) -> int:
    status = entry.get('status')
    return status if status is not None else -1


def _traffic_sort_value(entry: _TrafficEntry, column: int) -> float | str:
    match column:
        case 1:
            value = entry.get('time') or 0
        case 2:
            value = entry.get('method', '')
        case 3:
            value = entry.get('host', '')
        case 4:
            value = entry.get('path', '')
        case 5:
            value = _status_sort_value(entry)
        case 6:
            value = entry.get('size') or 0
        case 7:
            elapsed_ms = entry.get('ms')
            value = elapsed_ms if elapsed_ms is not None else -1
        case _:
            value = entry['id']
    return value


_HIGHLIGHT_BRUSH = QBrush(QColor(255, 235, 59, 60))
_INTERCEPT_BRUSH = QBrush(QColor(33, 150, 243, 70))
_DROPPED_BRUSH = QBrush(QColor(244, 67, 54, 70))
_NO_HIGHLIGHT_BRUSH = QBrush()


def _host_path_matches(entry: _TrafficEntry, text: str) -> bool:
    if not text:
        return False
    return text in entry.get('host', '').lower() or text in entry.get('path', '').lower()


def _row_brush(entry: _TrafficEntry, highlight_text: str) -> QBrush:
    if entry.get('dropped_request') or entry.get('dropped_response'):
        return _DROPPED_BRUSH
    if entry.get('was_intercepted'):
        return _INTERCEPT_BRUSH
    if _host_path_matches(entry, highlight_text):
        return _HIGHLIGHT_BRUSH
    return _NO_HIGHLIGHT_BRUSH


async def _is_complete_request(raw: bytes) -> bool:
    """Whether *raw* still has every byte its headers promise."""
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    try:
        head = await read_head(reader)
        if head is not None:
            await read_body(reader, head.headers)
    except ConnectionError, OSError, RuntimeError, ValueError:
        return False
    return head is not None


def _set_text_preserving_scroll(text_edit: QTextEdit, text: str) -> None:
    """setPlainText() always snaps scroll to the top - skip the no-op case and
    restore the scroll position on real updates so a growing/streaming
    response doesn't yank the view back to the top while you're reading it.
    """
    if text_edit.toPlainText() == text:
        return
    scrollbar = text_edit.verticalScrollBar()
    pos = scrollbar.value()
    text_edit.setPlainText(text)
    scrollbar.setValue(pos)


class _TableColumnResizer(QObject):
    """Makes every column of a QTableWidget Interactive-resizable except the
    last one, which has no drag handle and always fills whatever's left -
    and saves the resizable widths as the config's widths for ``table``.

    The last column deliberately doesn't use Qt's own Stretch resize mode:
    that doesn't reliably shrink back down once the other columns already
    overflow the viewport, which is exactly what let a table's header run
    off its own right edge. This does the same job by hand instead, and
    clamps any drag that would squeeze the last column below a sane minimum.
    """

    def __init__(
        self,
        table: QTableWidget,
        headers: tuple[str, ...],
        layout: Layout | None,
        settings_table: ColumnTable,
    ) -> None:
        super().__init__(table)
        self._table = table
        self._headers = headers
        self._layout = layout
        self._settings_table: ColumnTable = settings_table
        self._last_col = len(headers) - 1
        self._resizing = False

        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        self._resizing = True
        widths = self._load_widths()
        for col, label in enumerate(headers):
            if col == self._last_col:
                continue
            width = widths.get(label)
            if width:
                table.setColumnWidth(col, width)
            header.setSectionResizeMode(col, header.ResizeMode.Interactive)
        header.setSectionResizeMode(self._last_col, header.ResizeMode.Fixed)
        self._recompute_last()
        self._resizing = False

        header.sectionResized.connect(self._on_resized)
        table.viewport().installEventFilter(self)

    def _load_widths(self) -> Mapping[str, int]:
        if self._layout is None:
            return {}
        return self._layout.column_widths(self._settings_table)

    def _save_widths(self, widths: dict[str, int]) -> None:
        if self._layout is None:
            return
        self._layout.set_column_widths(self._settings_table, widths)

    def _recompute_last(self) -> None:
        table = self._table
        header = table.horizontalHeader()
        sum_others = sum(
            table.columnWidth(c) for c in range(len(self._headers)) if c != self._last_col
        )
        width = max(header.minimumSectionSize(), table.viewport().width() - sum_others)
        was_resizing = self._resizing
        self._resizing = True
        table.setColumnWidth(self._last_col, width)
        self._resizing = was_resizing

    def _on_resized(self, logical_index: int, _old_size: int, new_size: int) -> None:
        if self._resizing or logical_index == self._last_col:
            return
        if logical_index >= len(self._headers):
            return
        table = self._table
        header = table.horizontalHeader()
        min_last_width = header.minimumSectionSize()
        sum_others = sum(
            table.columnWidth(c) for c in range(len(self._headers)) if c != self._last_col
        )
        overflow = min_last_width - (table.viewport().width() - sum_others)
        if overflow > 0:
            clamped = max(header.minimumSectionSize(), new_size - overflow)
            if clamped != new_size:
                self._resizing = True
                table.setColumnWidth(logical_index, clamped)
                self._resizing = False
                new_size = clamped
        self._recompute_last()

        self._save_widths({**self._load_widths(), self._headers[logical_index]: new_size})

    @override
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and not self._resizing:
            # The viewport already has its final width, including scrollbar changes
            self._recompute_last()
        return False


class AutoReplaceRulesDialog(QDialog):
    """Dialog shown by the 'Auto replace' button - a rule table for
    search/replace transforms applied to request/response bodies (or
    headers/query params) as they pass through the proxy (see
    apply_auto_replace_rules/_header_rules/_query_rules in proxy/server.py).
    """

    def __init__(
        self,
        proxy_master: ProxyTrafficSource | None = None,
        layout: Layout | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._proxy_master = proxy_master
        self._layout = layout
        self.ui = UiRulesDialog()
        self.ui.setup_ui(self)
        self.setWindowTitle(tr('ui.gui.proxy_tab.auto_replace_rules'))
        self.resize(950, 500)

        self.ui.rulesTable.setEditTriggers(
            self.ui.rulesTable.EditTrigger.DoubleClicked
            | self.ui.rulesTable.EditTrigger.EditKeyPressed
        )
        self.ui.rulesTable.setSelectionBehavior(self.ui.rulesTable.SelectionBehavior.SelectRows)
        self.ui.rulesTable.setSelectionMode(self.ui.rulesTable.SelectionMode.ExtendedSelection)
        self.ui.rulesTable.verticalHeader().setVisible(False)
        self._col_resizer = _TableColumnResizer(
            self.ui.rulesTable,
            _RULES_TABLE_COLUMN_KEYS,
            self._layout,
            'auto_replace_rules',
        )

        self._rules: list[_AutoReplaceRule] = (
            list(proxy_master.get_auto_replace_rules())
            if proxy_master is not None and hasattr(proxy_master, 'get_auto_replace_rules')
            else []
        )
        self._loading = False
        self._render_rules()

        self.ui.rulesTable.itemChanged.connect(self._on_item_changed)
        self.ui.addRuleButton.clicked.connect(self._add_rule)
        self.ui.duplicateRuleButton.clicked.connect(self._duplicate_selected)
        self.ui.deleteRuleButton.clicked.connect(self._delete_selected)
        self.ui.importButton.clicked.connect(self._import_rules)
        self.ui.exportButton.clicked.connect(self._export_rules)

    @staticmethod
    def _default_rule() -> _AutoReplaceRule:
        return {
            'enabled': True,
            'direction': RuleDirection.BOTH,
            'type': AutoReplaceType.PLAIN,
            'match': '',
            'replacement': '',
            'host_filter': '',
            'path_filter': '',
        }

    def _render_rules(self) -> None:
        table = self.ui.rulesTable
        self._loading = True
        table.setRowCount(len(self._rules))
        for row, rule in enumerate(self._rules):
            enabled_item = QTableWidgetItem()
            enabled_item.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            enabled_item.setCheckState(
                Qt.CheckState.Checked if rule.get('enabled', True) else Qt.CheckState.Unchecked
            )
            table.setItem(row, 0, enabled_item)

            direction_box = CompactCellComboBox(text_inset=6, arrow_inset=12)
            for label, value in _direction_options():
                direction_box.addItem(label, value)
            direction_index = direction_box.findData(rule.get('direction', RuleDirection.BOTH))
            direction_box.setCurrentIndex(max(0, direction_index))

            def _direction_changed(_index: int, r: int = row) -> None:
                self._on_direction_changed(r)

            direction_box.currentIndexChanged.connect(_direction_changed)
            table.setCellWidget(row, 1, direction_box)

            type_box = CompactCellComboBox(text_inset=6, arrow_inset=12)
            for label, value in _type_options():
                type_box.addItem(label, value)
            type_index = type_box.findData(rule.get('type', AutoReplaceType.PLAIN))
            type_box.setCurrentIndex(max(0, type_index))

            def _type_changed(_index: int, r: int = row) -> None:
                self._on_type_changed(r)

            type_box.currentIndexChanged.connect(_type_changed)
            table.setCellWidget(row, 2, type_box)

            for col, key in (
                (3, 'match'),
                (4, 'replacement'),
                (5, 'host_filter'),
                (6, 'path_filter'),
            ):
                table.setItem(row, col, QTableWidgetItem(str(rule.get(key, ''))))
        self._loading = False

    def _save(self) -> None:
        if self._proxy_master is not None and hasattr(self._proxy_master, 'set_auto_replace_rules'):
            self._proxy_master.set_auto_replace_rules(self._rules)

    def _on_direction_changed(self, row: int) -> None:
        if self._loading or row >= len(self._rules):
            return
        widget = cast('CompactCellComboBox', self.ui.rulesTable.cellWidget(row, 1))
        self._rules[row]['direction'] = str(widget.currentData() or RuleDirection.BOTH)
        self._save()

    def _on_type_changed(self, row: int) -> None:
        if self._loading or row >= len(self._rules):
            return
        widget = cast('CompactCellComboBox', self.ui.rulesTable.cellWidget(row, 2))
        self._rules[row]['type'] = str(widget.currentData() or AutoReplaceType.PLAIN)
        self._save()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row, col = item.row(), item.column()
        if row >= len(self._rules):
            return
        if col == 0:
            self._rules[row]['enabled'] = item.checkState() == Qt.CheckState.Checked
            self._save()
            return
        key = {3: 'match', 4: 'replacement', 5: 'host_filter', 6: 'path_filter'}.get(col)
        if key is None:
            return
        self._rules[row][key] = item.text()
        self._save()

    def _selected_rows(self) -> list[int]:
        return sorted({idx.row() for idx in self.ui.rulesTable.selectionModel().selectedRows()})

    def _add_rule(self) -> None:
        self._rules.append(self._default_rule())
        self._render_rules()
        self._save()

    def _duplicate_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for row in rows:
            self._rules.append(self._rules[row].copy())
        self._render_rules()
        self._save()

    def _delete_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for row in sorted(rows, reverse=True):
            del self._rules[row]
        self._render_rules()
        self._save()

    def _import_rules(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            tr('ui.gui.proxy_tab.import_auto_replace_rules'),
            '',
            tr('ui.gui.proxy_tab.json_files_json_all_files'),
        )
        if not file_path:
            return
        try:
            rules = [
                self._default_rule() | checked_rule(rule)
                for rule in _load_imported_rule_objects(file_path)
            ]
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(
                self,
                tr('ui.gui.proxy_tab.import_failed'),
                tr('ui.gui.proxy_tab.could_not_import_rules_value', value0=exc),
            )
            return
        self._rules = rules
        self._render_rules()
        self._save()

    def _export_rules(self) -> None:
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            tr('ui.gui.proxy_tab.export_auto_replace_rules'),
            'auto_replace_rules.json',
            tr('ui.gui.proxy_tab.json_files_json'),
        )
        if not file_path:
            return
        try:
            with pathlib.Path(file_path).open('w', encoding='utf-8') as handle:
                json.dump({'rules': self._rules}, handle, indent=2)
        except OSError as exc:
            QMessageBox.warning(
                self,
                tr('ui.gui.proxy_tab.export_failed'),
                tr('ui.gui.proxy_tab.could_not_export_rules_value', value0=exc),
            )


class ProxyTrafficTab(QWidget):
    """Shows every request the Roblox Env Proxy has seen, not just the intercepted hosts.

    'Intercepted' has multiple unrelated meanings in this codebase: whether
    Fleasion TLS-terminated a host at all (``entry['intercepted']``, an
    architectural detail), whether a request/response matches this tab's own
    intercept-and-edit field and got paused for you to act on
    (``entry['pending_stage']``, driving the blue highlight and pause/edit/
    forward/drop flow), and separately, ``enableCheckBox`` here decides
    whether hosts OUTSIDE Fleasion's own feature set get decrypted/logged at
    all - Fleasion's own features work either way.
    """

    def __init__(
        self,
        settings: Settings | None,
        proxy_master: ProxyTrafficSource | None = None,
        parent: QWidget | None = None,
        *,
        layout: Layout | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._layout = layout
        self._proxy_master = proxy_master
        self._rules_dialog: AutoReplaceRulesDialog | None = None

        self.ui = Ui_ProxyTab()
        self.ui.setupUi(self)
        # Inset the generated content while keeping the footer flush with other tabs
        self.ui.verticalLayout_3.setContentsMargins(0, 0, 0, 0)
        self.ui.verticalLayout_3.setSpacing(0)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        PageMargins(content_layout, panel_page_margins)
        content_layout.setSpacing(GAP)
        while self.ui.verticalLayout_3.count():
            item = self.ui.verticalLayout_3.takeAt(0)
            if item is None:
                continue
            if (child_layout := item.layout()) is not None:
                child_layout.setParent(None)
                child_layout.setSpacing(GAP)
                content_layout.addLayout(child_layout)
            elif (child_widget := item.widget()) is not None:
                content_layout.addWidget(child_widget)
        self.ui.verticalLayout_3.addWidget(content, 1)

        self.ui.trafficTable.setColumnCount(len(_TABLE_COLUMN_KEYS))
        self.ui.trafficTable.setHorizontalHeaderLabels(_table_headers())
        self.ui.trafficTable.verticalHeader().setVisible(False)
        self.ui.trafficTable.setEditTriggers(self.ui.trafficTable.EditTrigger.NoEditTriggers)
        self.ui.trafficTable.setSelectionBehavior(self.ui.trafficTable.SelectionBehavior.SelectRows)
        self.ui.trafficTable.setSelectionMode(self.ui.trafficTable.SelectionMode.ExtendedSelection)
        self.ui.trafficTable.setSortingEnabled(True)
        header = self.ui.trafficTable.horizontalHeader()
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        # Column widths are user-resizable and persisted the same way the
        # scraper's cache table does it - see _TableColumnResizer for why the
        # last column doesn't just use Qt's own Stretch resize mode.
        self._col_resizer = _TableColumnResizer(
            self.ui.trafficTable,
            _TABLE_COLUMN_KEYS,
            self._layout,
            'proxy_traffic',
        )

        self.ui.filterEdit.textChanged.connect(self._apply_filter)
        self.ui.highlightEdit.textChanged.connect(self._apply_highlight)
        current_intercept_match = (
            self._proxy_master.get_env_proxy_intercept_match()
            if self._proxy_master is not None
            else ''
        )
        self.ui.interceptEdit.setText(current_intercept_match)
        self.ui.interceptEdit.textChanged.connect(self._on_intercept_text_changed)
        # The dashboard can be destroyed and recreated without restarting
        # ProxyMaster (close-to-tray). Its session-only interception state
        # must survive that UI lifecycle and match the actual running proxy
        current_intercept_all = (
            self._proxy_master.get_env_proxy_intercept_all()
            if self._proxy_master is not None
            else False
        )
        self.ui.enableCheckBox.setChecked(current_intercept_all)
        self.ui.enableCheckBox.toggled.connect(self._on_intercept_all_toggled)

        help_btn = QPushButton(tr('ui.gui.proxy_tab.text'))
        # Match the native height of the neighboring buttons.  This is the same
        # approach used by the replacer footer help button: constrain width only
        # and let the active Qt style choose the vertical geometry.
        help_btn.setFlat(True)
        help_btn.setFixedWidth(24)
        help_btn.setToolTip(tr('ui.gui.proxy_tab.about_this_tab'))
        help_btn.clicked.connect(self._show_help)
        self.ui.horizontalLayout_3.insertWidget(
            self.ui.horizontalLayout_3.indexOf(self.ui.clearButton), help_btn
        )

        self.ui.clearButton.clicked.connect(self._clear_traffic)
        self.ui.autoReplace.clicked.connect(self._show_rules_dialog)
        self.ui.trafficTable.itemSelectionChanged.connect(self._on_selection_changed)
        self.ui.trafficTable.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.ui.trafficTable.customContextMenuRequested.connect(self._show_table_context_menu)
        # The request box is always editable - not just while held - so an
        # already-completed request can be tweaked and re-sent with R.
        self.ui.requestText.setReadOnly(False)

        forward_menu = QMenu(self)
        forward_menu.addAction(
            tr('ui.gui.proxy_tab.forward_selected'),
            lambda: self._resolve_action(InterceptAction.FORWARD, all_rows=False),
        )
        forward_menu.addAction(
            tr('ui.gui.proxy_tab.forward_all'),
            lambda: self._resolve_action(InterceptAction.FORWARD, all_rows=True),
        )
        self.ui.forwardButton.setMenu(forward_menu)

        drop_menu = QMenu(self)
        drop_menu.addAction(
            tr('ui.gui.proxy_tab.drop_selected'),
            lambda: self._resolve_action(InterceptAction.DROP, all_rows=False),
        )
        drop_menu.addAction(
            tr('ui.gui.proxy_tab.drop_all'),
            lambda: self._resolve_action(InterceptAction.DROP, all_rows=True),
        )
        self.ui.dropButton.setMenu(drop_menu)

        # A/D/R act on the selected row - forward/drop only apply while it's
        # actually held, replay works on any row. Guarded so typing those
        # letters into the filter/highlight/intercept fields or the request/
        # response boxes never triggers them.
        self._make_shortcut(
            'A', lambda: self._resolve_action(InterceptAction.FORWARD, all_rows=False)
        )
        self._make_shortcut('D', lambda: self._resolve_action(InterceptAction.DROP, all_rows=False))
        self._make_shortcut('R', self._replay_selected)

        self._traffic: list[_TrafficEntry] = []
        self._traffic_render_pending = False
        self._traffic_sort_pending = False
        self.ui.trafficTable.horizontalHeader().sortIndicatorChanged.connect(
            self._on_traffic_sort_changed
        )
        self._entries_by_id: dict[int, _TrafficEntry] = {}
        self._displayed_entry_id: int | None = None
        # The request box is editable for whichever entry is displayed, held
        # or not - this is the id of the entry currently loaded into it, so a
        # poll refresh only re-fetches the preview when you've switched to a
        # different entry, never while you're mid-edit on this one (R replays
        # whatever's in the box, so edits on an already-completed request
        # need to survive polling too).
        self._loaded_request_entry_id: int | None = None
        # What the request box was filled from. Replaying builds on these bytes,
        # since the text can't stand in for a binary or compressed body.
        self._loaded_request_raw = b''
        self._loaded_request_preview = ''
        # (entry_id, stage) of a held response whose raw editable bytes are
        # currently loaded into the response box - same reload-avoidance idea
        # as above, but only for the response side while it's actually held.
        self._loaded_pending_response_key: _PendingResponseKey | None = None
        self._loaded_completed_response_key: _CompletedResponseKey | None = None

        # Unlike enableCheckBox, "Preserve" DOES persist across launches -
        # it decides whether traffic (rows, requests, responses, and their
        # color tint) gets saved to disk and reloaded on the next launch.
        # Set the checkbox and load any previously-saved rows BEFORE wiring
        # the toggled signal, so restoring the saved state doesn't get
        # mistaken for the user flipping it (which would re-save/clear it).
        preserve_enabled = self._settings is not None and self._settings.proxy_traffic_preserve
        self._preserve_enabled = preserve_enabled
        self._preserved_traffic: list[_TrafficEntry] = []
        # Preserved rows use negative synthetic ids (-N..-1) so they can
        # never collide with a live proxy log id, which always restarts at 0
        # on every launch. This offset shifts the DISPLAYED '#' so the two
        # ranges read as one continuous sequence instead of jumping to
        # negative numbers: preserved rows show as 0..N-1, and newly-captured
        # live rows continue right on from N - with no preserved rows (the
        # common case), it's just entry_id unchanged, exactly as before.
        self._traffic_id_display_offset = 0
        self._last_saved_preserve_fingerprint: tuple[tuple[object, ...], ...] | None = None

        # A full log takes a moment to read and write, so both run in the background.
        # Nothing is saved until the load ends, or the save would replace unread rows.
        self._preserve_jobs = Jobs(self, limit=1)
        self._preserve_loaded = False
        self._preserve_saving = False
        self.ui.preserveCheckBox.setChecked(preserve_enabled)
        self.ui.preserveCheckBox.toggled.connect(self._on_preserve_toggled)

        # Interception pauses a live connection, so poll faster than the
        # plain-traffic-log case to keep the wait for a human to notice small.
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(400)
        self._poll_timer.timeout.connect(self._poll_traffic)
        self._poll_timer.start()

        # Saving to disk on every 400ms poll would mean rewriting the entire
        # (potentially large, request/response bodies included) traffic log
        # that often - a separate, much slower timer keeps disk writes rare
        # while still saving promptly after real changes (see the fingerprint
        # check in _maybe_save_preserved_traffic).
        self._preserve_save_timer = QTimer(self)
        self._preserve_save_timer.setInterval(_PRESERVE_SAVE_INTERVAL_MS)
        self._preserve_save_timer.timeout.connect(self._maybe_save_preserved_traffic)
        self._preserve_save_timer.start()
        if (app := QApplication.instance()) is not None:
            app.aboutToQuit.connect(self._save_preserved_traffic_on_quit)

        if preserve_enabled:
            self._load_preserved_traffic()
        else:
            self._preserve_loaded = True
            if self._settings is not None:
                TRAFFIC_FILE.delete()

        # Same bottom-right footer pattern used by every other tab's own
        # "Clear Cache" button (settings/subplace/modifications/rando_stuff
        # tabs) - a Fixed-height footer row, right-aligned via addStretch(),
        # appended as the LAST item of the tab's root layout.
        footer_widget = TabFooter()
        footer_layout = footer_widget.content_layout
        warning_label = QLabel(tr('ui.gui.proxy_tab.warning_this_tab_may_expose_your_roblox'))
        style_text(warning_label, tone='warning')
        footer_layout.addWidget(warning_label)
        footer_layout.addStretch()
        footer_layout.addWidget(delete_cache.ClearCacheButton())
        self.ui.verticalLayout_3.addWidget(footer_widget)

        self._refresh_traffic()

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._refresh_traffic()

    def _poll_traffic(self) -> None:
        if self.isVisible() or self._preserve_enabled:
            self._refresh_traffic()

    def _on_traffic_sort_changed(self, _column: int, _order: Qt.SortOrder) -> None:
        self._traffic_sort_pending = True

    def _refresh_traffic(self) -> None:
        live = [] if self._proxy_master is None else self._proxy_master.inspector.entries()
        traffic = self._preserved_traffic + live
        if (
            traffic == self._traffic
            and not self._traffic_render_pending
            and not self._traffic_sort_pending
        ):
            return
        self._traffic = traffic
        if not self.isVisible():
            self._traffic_render_pending = True
            return
        self._traffic_render_pending = False
        self._render_table()

    def _row_entry_id(self, row: int) -> int | None:
        item = self.ui.trafficTable.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _selected_entry_ids(self) -> set[int]:
        rows = self.ui.trafficTable.selectionModel().selectedRows()
        ids = (self._row_entry_id(index.row()) for index in rows)
        return {entry_id for entry_id in ids if entry_id is not None}

    def _display_row_number(self, entry_id: int) -> int:
        return entry_id + self._traffic_id_display_offset

    def _render_table(self) -> None:
        filter_text = self.ui.filterEdit.text().strip().lower()
        highlight_text = self.ui.highlightEdit.text().strip().lower()
        table = self.ui.trafficTable

        # Preserve the full selection while rows are replaced and re-sorted
        selected_ids = self._selected_entry_ids()
        current_id = self._row_entry_id(table.currentRow())

        rows = [
            entry
            for entry in self._traffic
            if not filter_text
            or filter_text in entry.get('host', '').lower()
            or filter_text in entry.get('path', '').lower()
            or filter_text in entry.get('method', '').lower()
        ]
        old_entries = self._entries_by_id
        self._entries_by_id = {entry['id']: entry for entry in rows}

        scrollbar = table.verticalScrollBar()
        saved_scroll_value = scrollbar.value()
        was_at_bottom = saved_scroll_value >= scrollbar.maximum() - 2

        header = table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        # In number order every row's key is its ID plus the same display offset.
        # Resolve the order in Python instead of fetching every item through Qt twice
        by_id = (
            sort_column == 0 and table.isSortingEnabled() and len(self._entries_by_id) == len(rows)
        )
        descending = header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        blocker = QSignalBlocker(table)
        same_rows = (
            len(old_entries) == len(rows)
            and list(old_entries) == list(self._entries_by_id)
            and table.rowCount() == len(rows)
        )
        removed_ids: set[int] = set()
        added_ids: set[int] = set()
        incremental = same_rows and not self._traffic_sort_pending
        may_update_rows = not same_rows and not self._traffic_sort_pending and sort_column == 0
        if (
            may_update_rows
            and old_entries
            and len(old_entries) == table.rowCount()
            and len(self._entries_by_id) == len(rows)
        ):
            removed_ids = old_entries.keys() - self._entries_by_id.keys()
            added_ids = self._entries_by_id.keys() - old_entries.keys()
            incremental = len(removed_ids) + len(added_ids) <= max(16, len(old_entries) // 4)
        changed_rows: list[tuple[int, _TrafficEntry]] = []
        removed_rows: list[int] = []
        seen_ids: set[int] = set()
        if incremental:
            previous_ids = sorted(old_entries, reverse=descending) if by_id else None

            # The derived order trusts the table to still match the last render.
            # Its ends are cheap to check and catch a table changed elsewhere
            if previous_ids and (
                self._row_entry_id(0) != previous_ids[0]
                or self._row_entry_id(len(previous_ids) - 1) != previous_ids[-1]
            ):
                incremental = False
            for row in range(table.rowCount() if incremental else 0):
                entry_id = (
                    previous_ids[row] if previous_ids is not None else self._row_entry_id(row)
                )
                if entry_id is None or entry_id in seen_ids or entry_id not in old_entries:
                    incremental = False
                    break
                seen_ids.add(entry_id)
                if entry_id in removed_ids:
                    removed_rows.append(row)
                    continue
                entry = self._entries_by_id[entry_id]
                if entry != old_entries[entry_id]:
                    if sort_column != 0 and _traffic_sort_value(
                        entry, sort_column
                    ) != _traffic_sort_value(old_entries[entry_id], sort_column):
                        # Rebuilding restores source order when sort keys become equal
                        incremental = False
                        break
                    changed_rows.append((row - len(removed_rows), entry))
        # Keep the live numeric sort for small changes. A bulk rebuild must finish
        # filling all columns before Qt is allowed to move the rows
        live_sort = incremental and by_id
        if not live_sort:
            table.setSortingEnabled(False)
        if incremental:
            for row in reversed(removed_rows):
                table.removeRow(row)
            for entry in rows:
                if entry['id'] in added_ids:
                    row = table.rowCount()
                    table.insertRow(row)
                    changed_rows.append((row, entry))
        else:
            table.setRowCount(len(rows))
            changed_rows = list(enumerate(rows))
        self._traffic_sort_pending = False
        for row, entry in changed_rows:
            entry_id = entry['id']
            display_number = self._display_row_number(entry_id)
            elapsed_ms = entry.get('ms')
            items = (
                NumericSortItem(display_number, str(display_number)),
                NumericSortItem(entry.get('time') or 0, _format_timestamp(entry.get('time'))),
                QTableWidgetItem(entry.get('method', '')),
                QTableWidgetItem(entry.get('host', '')),
                QTableWidgetItem(entry.get('path', '')),
                NumericSortItem(_status_sort_value(entry), _format_status(entry)),
                NumericSortItem(entry.get('size') or 0, _format_size(entry.get('size'))),
                NumericSortItem(
                    elapsed_ms if elapsed_ms is not None else -1, _format_ms(elapsed_ms)
                ),
            )
            brush = _row_brush(entry, highlight_text)
            # Fill the sort key last, since setting it can immediately move the row
            for col in reversed(range(len(items))):
                item = items[col]
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, entry_id)
                item.setBackground(brush)
                table.setItem(row, col, item)
        if not live_sort:
            table.setSortingEnabled(True)

        table.clearSelection()
        selection_model = table.selectionModel()
        select_flags = (
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        )
        current_row = -1
        rows_to_check = table.rowCount() if selected_ids or current_id is not None else 0
        sorted_ids = (
            sorted(self._entries_by_id, reverse=descending) if by_id and rows_to_check else None
        )
        for row in range(rows_to_check):
            entry_id = sorted_ids[row] if sorted_ids is not None else self._row_entry_id(row)
            if entry_id in selected_ids:
                # selectRow() clears any prior selection instead of adding to
                # it (despite what the Qt docs imply) - selecting through the
                # model directly with explicit Select|Rows flags is what
                # actually accumulates a multi-row selection.
                selection_model.select(table.model().index(row, 0), select_flags)
            if entry_id == current_id:
                current_row = row
        if current_row >= 0:
            # NoUpdate: setCurrentCell()'s 2-arg form clears the selection to
            # just this cell by default, which would blow away the multi-row
            # selection just restored above.
            table.setCurrentCell(current_row, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
        del blocker

        if current_row >= 0 and current_id is not None:
            self._show_entry(self._entries_by_id[current_id])
        elif current_id is not None:
            # The previously current request scrolled out of the log's cap.
            self._displayed_entry_id = None
            self._loaded_request_entry_id = None
            self._loaded_pending_response_key = None
            self._loaded_completed_response_key = None
            self.ui.requestText.clear()
            self.ui.responseText.clear()
            self.ui.requestTitle.setText(tr('ui.gui.proxy_tab.request'))
            self.ui.responseTitle.setText(tr('ui.gui.proxy_tab.response'))

        # setCurrentCell() auto-scrolls to keep the current cell visible, which
        # would yank the view to wherever the selected row landed. Force the
        # scroll position back to whatever it actually was (or the new bottom,
        # if that's where the user already was) so selecting/refreshing never
        # moves the viewport on its own.
        if was_at_bottom:
            scrollbar.setValue(scrollbar.maximum())
        else:
            scrollbar.setValue(saved_scroll_value)

    def _on_selection_changed(self) -> None:
        entry_id = self._row_entry_id(self.ui.trafficTable.currentRow())
        entry = self._entries_by_id.get(entry_id) if entry_id is not None else None
        if entry is not None:
            self._show_entry(entry)
        else:
            self._displayed_entry_id = None
            self._loaded_request_entry_id = None
            self._loaded_pending_response_key = None
            self._loaded_completed_response_key = None
            self.ui.requestText.clear()
            self.ui.responseText.clear()
            self.ui.requestTitle.setText(tr('ui.gui.proxy_tab.request'))
            self.ui.responseTitle.setText(tr('ui.gui.proxy_tab.response'))

    def _show_entry(self, entry: _TrafficEntry) -> None:
        # Never inject any note/annotation into the box text itself - it's
        # editable, and whatever's in there gets submitted verbatim as the
        # actual request/response body (held) or as what R replays (not
        # held). "Held" is signaled entirely outside the editable content:
        # the group box title and the response box's read-only state.
        self._displayed_entry_id = entry['id']
        pending_stage = entry.get('pending_stage')

        # The request box is always editable, whether this entry is
        # currently held or already completed - R replays whatever's in it.
        # Only (re)load it from the live preview the moment you switch to a
        # DIFFERENT entry; while it's still this same entry, leave the box
        # alone so a poll refresh never overwrites an in-progress edit or
        # resets your caret. Load the same pretty-printed/decompressed text
        # the read-only preview uses (not the raw wire bytes) so it's
        # actually readable while editing; rebuild_edited_message() on
        # submit/replay turns it back into valid wire bytes regardless of
        # how it's formatted here.
        if self._loaded_request_entry_id != entry['id']:
            self._loaded_request_raw = bytes(entry.get('request_raw') or b'')
            self._loaded_request_preview = self._format_preview(Direction.REQUEST, entry)
            _set_text_preserving_scroll(self.ui.requestText, self._loaded_request_preview)
            self._loaded_request_entry_id = entry['id']

        # The response box only becomes editable while actually held for the
        # response stage - same "load once, then leave it alone" idea as the
        # request box used to have, scoped to just that case now.
        pending_response_key = (
            (entry['id'], Direction.RESPONSE) if pending_stage is Direction.RESPONSE else None
        )
        if pending_response_key != self._loaded_pending_response_key:
            if pending_stage is Direction.RESPONSE:
                _set_text_preserving_scroll(
                    self.ui.responseText,
                    self._format_preview(Direction.RESPONSE, entry),
                )
            self._loaded_pending_response_key = pending_response_key

        if pending_stage is not Direction.RESPONSE:
            completed_response_key = (entry['id'], entry.get('response_raw'))
            if completed_response_key != self._loaded_completed_response_key:
                _set_text_preserving_scroll(
                    self.ui.responseText,
                    self._format_preview(Direction.RESPONSE, entry),
                )
                self._loaded_completed_response_key = completed_response_key

        self.ui.responseText.setReadOnly(pending_stage is not Direction.RESPONSE)
        self.ui.requestTitle.setText(
            tr('ui.gui.proxy_tab.request_held_editable_then_forward_drop')
            if pending_stage is Direction.REQUEST
            else tr('ui.gui.proxy_tab.request')
        )
        self.ui.responseTitle.setText(
            tr('ui.gui.proxy_tab.response_held_editable_then_forward_drop')
            if pending_stage is Direction.RESPONSE
            else tr('ui.gui.proxy_tab.response')
        )

    def _format_preview(self, stage: Direction, entry: _TrafficEntry) -> str:
        if self._proxy_master is None:
            return ''
        inspector = self._proxy_master.inspector
        text = (
            inspector.request_preview(entry)
            if stage is Direction.REQUEST
            else inspector.response_preview(entry)
        )
        if not text and entry.get('method') == HTTPMethod.CONNECT:
            return tr('proxy.tunnel_note')
        return text

    def _resolve_action(self, action: InterceptAction, all_rows: bool) -> None:
        if self._proxy_master is None:
            return
        inspector = self._proxy_master.inspector
        selected = self._selected_entry_ids()
        for entry_id, stage in inspector.held():
            if all_rows or entry_id in selected:
                text = None if all_rows else self._text_shown_for(entry_id, stage)
                inspector.submit(entry_id, stage, action, text)
        self._refresh_traffic()

    def _text_shown_for(self, entry_id: int, stage: Direction) -> str | None:
        """Return the text box content for a held message, or None if it isn't the one shown."""
        if stage is Direction.REQUEST and self._loaded_request_entry_id == entry_id:
            return self.ui.requestText.toPlainText()
        if self._loaded_pending_response_key == (entry_id, stage):
            return self.ui.responseText.toPlainText()
        return None

    def _make_shortcut(self, key: str, handler: _ShortcutHandler) -> QShortcut:
        shortcut = QShortcut(QKeySequence(key), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(lambda: self._run_if_not_typing(handler))
        return shortcut

    def _run_if_not_typing(self, handler: _ShortcutHandler) -> None:
        focused = QApplication.focusWidget()
        if isinstance(focused, (QLineEdit, QTextEdit)):
            return
        handler()

    def _replay_selected(self) -> None:
        """Resend the request in the box, edited or not.

        A live row gets the new response in place. A preserved row is no longer in
        the proxy's log, so its request goes out as a new live row instead.
        """
        if self._proxy_master is None:
            return
        entry = (
            self._entries_by_id.get(self._displayed_entry_id)
            if self._displayed_entry_id is not None
            else None
        )
        if entry is None:
            return

        # Only whole requests go out, as a server would wait for the missing part
        raw = rebuild_edited_message(
            self.ui.requestText.toPlainText(),
            self._loaded_request_raw,
            self._loaded_request_preview,
        )
        if entry['method'] == HTTPMethod.CONNECT:
            self._show_replay_error(tr('ui.gui.proxy_tab.replay_not_decrypted'))
            return
        if not asyncio.run(_is_complete_request(raw)):
            self._show_replay_error(tr('ui.gui.proxy_tab.replay_incomplete'))
            return
        if not self._proxy_master.is_running:
            self._show_replay_error(tr('ui.gui.proxy_tab.replay_proxy_off'))
            return

        # The proxy sends the bytes its own row holds
        inspector = self._proxy_master.inspector
        target = inspector.find(entry['id']) or inspector.record(
            entry['host'], entry['port'], entry['method'], entry['path'], intercepted=True
        )
        previous = target['request_raw']
        target['request_raw'] = raw
        if not self._proxy_master.replay_env_proxy_request(target['id']):
            target['request_raw'] = previous
            self._show_replay_error(tr('ui.gui.proxy_tab.replay_proxy_off'))

    def _show_replay_error(self, text: str) -> None:
        QMessageBox.warning(self, tr('ui.gui.proxy_tab.replay_failed'), text)

    def _show_table_context_menu(self, pos: QPoint) -> None:
        # When multiple rows are selected, correlate to whichever one is
        # already driving the request/response boxes (same row the A/D/R
        # shortcuts act on) - no separate "which row did you right-click"
        # logic needed.
        entry = (
            self._entries_by_id.get(self._displayed_entry_id)
            if self._displayed_entry_id is not None
            else None
        )
        if entry is None:
            return
        menu = QMenu(self)
        menu.addAction(
            tr('ui.gui.proxy_tab.copy_request'),
            lambda: self._copy_to_clipboard(self.ui.requestText.toPlainText()),
        )
        menu.addAction(
            tr('ui.gui.proxy_tab.copy_response'),
            lambda: self._copy_to_clipboard(self.ui.responseText.toPlainText()),
        )
        menu.exec(self.ui.trafficTable.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _copy_to_clipboard(self, text: str) -> None:
        QApplication.clipboard().setText(text)

    def _apply_filter(self, _text: str) -> None:
        self._render_table()

    def _on_intercept_text_changed(self, text: str) -> None:
        """Interception is armed purely by this field being non-empty - nothing else gates it.

        This field only decides what gets held going forward; it does not
        control the blue highlight - that tracks entries that were ACTUALLY
        paused (``entry['was_intercepted']``), not a live text re-match.
        """
        if self._proxy_master is not None and hasattr(
            self._proxy_master, 'set_env_proxy_intercept_match'
        ):
            self._proxy_master.set_env_proxy_intercept_match(text)

    def _on_intercept_all_toggled(self, checked: bool) -> None:
        """Widen/narrow decryption+logging to hosts beyond Fleasion's own
        feature set. Those feature hosts (texture stripper, custom FastFlags,
        username spoofer, etc.) keep working regardless of this toggle.
        """
        if self._proxy_master is not None and hasattr(
            self._proxy_master, 'set_env_proxy_intercept_all'
        ):
            self._proxy_master.set_env_proxy_intercept_all(checked)

    def _on_preserve_toggled(self, checked: bool) -> None:
        """Unlike enableCheckBox, this setting DOES persist across launches."""
        self._preserve_enabled = checked
        if self._settings is not None:
            self._settings.proxy_traffic_preserve = checked
        if checked:
            self._maybe_save_preserved_traffic(force=True)
        else:
            # Preserve is off - don't keep stale rows around for a future
            # re-enable, and stop showing the ones already loaded this run.
            self._forget_preserved_traffic()
            self._refresh_traffic()

    def _load_preserved_traffic(self) -> None:
        # The proxy's log outlives this tab, so some saved rows can still be live
        entries = [] if self._proxy_master is None else self._proxy_master.inspector.entries()
        live = {(entry['time'], entry['host']) for entry in entries}

        def done(entries: list[_TrafficEntry]) -> None:
            self._preserve_loaded = True
            self._preserved_traffic = entries
            self._traffic_id_display_offset = len(entries)

            # Every row gets a new number, which only a full render applies
            self._traffic_sort_pending = True
            self._refresh_traffic()

        # A load that fails leaves the file alone, as nothing is saved without it
        self._preserve_jobs.run(lambda: TRAFFIC_FILE.load(live), done, lambda _error: None)

    def _forget_preserved_traffic(self) -> None:
        """Delete the saved rows, along with any load or save still running."""
        self._preserve_jobs.advance()
        self._preserve_loaded = True
        self._preserve_saving = False
        TRAFFIC_FILE.delete()
        self._preserved_traffic = []
        self._last_saved_preserve_fingerprint = None

    def _maybe_save_preserved_traffic(self, force: bool = False) -> None:
        if not self._preserve_enabled or not self._preserve_loaded or self._preserve_saving:
            return
        fingerprint = self._preserve_fingerprint()
        if not force and fingerprint == self._last_saved_preserve_fingerprint:
            return
        self._last_saved_preserve_fingerprint = fingerprint
        entries = self._traffic
        ticket = TRAFFIC_FILE.next_save()

        def save() -> float:
            started = perf_counter()
            TRAFFIC_FILE.save(entries, ticket)
            return perf_counter() - started

        def done(elapsed: float) -> None:
            self._preserve_saving = False
            wait = round(elapsed * 1000 * _PRESERVE_SAVE_IDLE_FACTOR)
            self._preserve_save_timer.start(max(_PRESERVE_SAVE_INTERVAL_MS, wait))

        def failed(_error: str) -> None:
            self._preserve_saving = False
            self._last_saved_preserve_fingerprint = None

        self._preserve_saving = True
        self._preserve_jobs.run(save, done, failed)

    def _save_preserved_traffic_on_quit(self) -> None:
        """Write what the timer hasn't saved yet, before the app exits."""
        if not self._preserve_enabled or not self._preserve_loaded:
            return
        self._refresh_traffic()
        if (
            self._preserve_fingerprint() == self._last_saved_preserve_fingerprint
            and not self._preserve_saving
        ):
            return
        try:
            TRAFFIC_FILE.save(self._traffic, TRAFFIC_FILE.next_save())
        except OSError as exc:
            log_buffer.log('Proxy', f'Could not save the traffic: {exc}')

    def _preserve_fingerprint(self) -> tuple[tuple[object, ...], ...]:
        return tuple(
            (
                entry.get('id'),
                entry.get('status'),
                entry.get('size'),
                entry.get('dropped_request'),
                entry.get('dropped_response'),
                entry.get('was_intercepted'),
            )
            for entry in self._traffic
        )

    def _apply_highlight(self, _text: str = '') -> None:
        self._recolor_rows()

    def _recolor_rows(self) -> None:
        """Recolor existing rows in place - no need to refetch traffic just to recolor."""
        table = self.ui.trafficTable
        highlight_text = self.ui.highlightEdit.text().strip().lower()
        for row in range(table.rowCount()):
            entry_id = self._row_entry_id(row)
            entry = self._entries_by_id.get(entry_id) if entry_id is not None else None
            brush = _row_brush(entry, highlight_text) if entry is not None else _NO_HIGHLIGHT_BRUSH
            for col in range(table.columnCount()):
                item = table.item(row, col)
                if item is not None:
                    item.setBackground(brush)

    def _clear_traffic(self) -> None:
        if self._proxy_master is not None:
            self._proxy_master.inspector.clear()
        self._forget_preserved_traffic()
        self._traffic = []
        self._render_table()

    def _show_rules_dialog(self) -> None:
        if self._rules_dialog is None:
            self._rules_dialog = AutoReplaceRulesDialog(self._proxy_master, self._layout, self)
        self._rules_dialog.show()
        self._rules_dialog.raise_()
        self._rules_dialog.activateWindow()

    def _show_help(self) -> None:
        msg = QMessageBox(self)
        msg.setWindowTitle(tr('ui.gui.proxy_tab.proxy_tab_help'))
        msg.setTextFormat(Qt.TextFormat.RichText)
        msg.setText(tr('ui.gui.proxy_tab.this_tab_shows_all_network_traffic_coming'))
        msg.exec()
        msg.deleteLater()
