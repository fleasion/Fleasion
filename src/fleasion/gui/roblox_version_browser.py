"""Browse Roblox's deploy history and choose a Player build to install and pin."""

from __future__ import annotations

import contextlib
import math
from datetime import UTC
from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fleasion.localization import tr, tr_count
from fleasion.modifications.roblox_versions import (
    Deployment,
    DeploymentError,
    is_downloadable,
    is_too_old_to_join,
    merge_deployments,
    normalise_version_hash,
    version_sort_key,
)
from fleasion.utils.threading import run_in_thread
from fleasion.widgets.sortable_table import SortableTable
from fleasion.widgets.table_items import NumericSortItem, TupleSortItem
from fleasion.widgets.text import style_text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from PySide6.QtGui import QCloseEvent

    from fleasion.modifications.roblox_versions import (
        ClientVersion,
        DeploymentClient,
        InstalledVersion,
    )


_COLUMN_VERSION: Final = 0
_COLUMN_BUILD: Final = 1
_COLUMN_DEPLOYED: Final = 2
_COLUMN_STATUS: Final = 3
_HASH_ROLE: Final = int(Qt.ItemDataRole.UserRole) + 1


def _deployed_item(deployment: Deployment) -> NumericSortItem:
    if deployment.deployed_at is None:
        # Only the live build can lack a date, as it may be too new for the history
        return NumericSortItem(math.inf, '')
    # The dates have no zone; reading them all as UTC keeps their order
    stamp = deployment.deployed_at.replace(tzinfo=UTC).timestamp()
    return NumericSortItem(stamp, deployment.deployed_at.strftime('%Y-%m-%d %H:%M'))


class RobloxVersionBrowserDialog(QDialog):
    """List deployed Player builds, newest first, and return the one chosen.

    After ``exec()`` accepts, `selected_hash` and `selected_version` name the
    build, from the list or typed by hand.
    """

    _history_loaded = Signal(object)  # list[Deployment]
    _history_failed = Signal(str)

    def __init__(
        self,
        client: DeploymentClient,
        *,
        live: ClientVersion | None,
        installed: Sequence[InstalledVersion],
        pinned: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._live = live
        self._installed = {item.version_hash for item in installed if item.managed}
        self._pinned = pinned
        self._closed = False
        self.selected_hash = ''
        self.selected_version = ''

        self.setWindowTitle(tr('modifications.versions.browser.title'))
        self.resize(720, 520)
        self._setup_ui()

        self._history_loaded.connect(self._apply_history)
        self._history_failed.connect(self._show_failure)
        self._load_history()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        description = QLabel(tr('modifications.versions.browser.description'))
        description.setWordWrap(True)
        style_text(description, tone='muted')
        layout.addWidget(description)

        self._search = QLineEdit()
        self._search.setPlaceholderText(tr('modifications.versions.browser.search'))
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter_rows)
        layout.addWidget(self._search)

        self._table = SortableTable(0, 4)
        self._table.setHorizontalHeaderLabels(
            [
                tr('modifications.versions.column.version'),
                tr('modifications.versions.column.build'),
                tr('modifications.versions.column.deployed'),
                tr('modifications.versions.column.status'),
            ]
        )
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(_COLUMN_VERSION, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COLUMN_BUILD, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_COLUMN_DEPLOYED, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COLUMN_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSortIndicator(_COLUMN_DEPLOYED, Qt.SortOrder.DescendingOrder)
        self._table.setSortingEnabled(True)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        self._table.itemDoubleClicked.connect(self._on_item_double_clicked)
        layout.addWidget(self._table, 1)

        self._status = QLabel(tr('modifications.versions.browser.loading'))
        self._status.setWordWrap(True)
        style_text(self._status, tone='muted')
        layout.addWidget(self._status)

        manual_row = QHBoxLayout()
        manual_row.addWidget(QLabel(tr('modifications.versions.browser.manual')))
        self._manual = QLineEdit()
        self._manual.setPlaceholderText(tr('modifications.versions.browser.manual_placeholder'))
        self._manual.textChanged.connect(self._on_manual_changed)
        manual_row.addWidget(self._manual, 1)
        layout.addLayout(manual_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self._copy_button = buttons.addButton(
            tr('modifications.versions.browser.copy'), QDialogButtonBox.ButtonRole.ActionRole
        )
        self._copy_button.setEnabled(False)
        self._copy_button.clicked.connect(self._copy_hash)
        self._accept_button = buttons.addButton(
            tr('modifications.versions.browser.install_pin'),
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        self._accept_button.setEnabled(False)
        self._accept_button.clicked.connect(self._accept_selection)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # Loading

    @run_in_thread
    def _load_history(self) -> None:
        try:
            history = self._client.deploy_history()
        except DeploymentError as exc:
            if not self._closed:
                with contextlib.suppress(RuntimeError):
                    self._history_failed.emit(str(exc))
            return
        if not self._closed:
            # The dialog may be deleted between the check and the emit
            with contextlib.suppress(RuntimeError):
                self._history_loaded.emit(history)

    def _live_deployment(self) -> list[Deployment]:
        if self._live is None:
            return []
        return [Deployment(self._live.version_hash, self._live.version, None)]

    def _apply_history(self, history: object) -> None:
        deployments = merge_deployments(
            list(history) if isinstance(history, list) else [],  # pyright: ignore[reportUnknownArgumentType]
            self._live_deployment(),
        )
        self._populate(deployments)

    def _show_failure(self, error: str) -> None:
        # The live build is still offered when the history cannot be read
        self._populate(merge_deployments([], self._live_deployment()))
        self._status.setText(tr('modifications.versions.browser.failed', error=error))
        style_text(self._status, tone='error')

    def _is_unavailable(self, version_hash: str, version: str) -> bool:
        # A deleted build that is already installed can still be pinned
        return version_hash not in self._installed and not is_downloadable(version_hash, version)

    def _is_too_old(self, version: str) -> bool:
        return self._live is not None and is_too_old_to_join(version, self._live.version)

    def _is_joinable(self, version: str) -> bool:
        return self._live is not None and bool(version) and not self._is_too_old(version)

    def _join_text(self, version: str) -> str:
        if self._is_too_old(version):
            return tr('modifications.versions.status.too_old')
        if self._is_joinable(version):
            return tr('modifications.versions.status.joinable')
        return ''

    def _status_text(self, version_hash: str, version: str) -> str:
        if version_hash == self._pinned:
            return tr('modifications.versions.status.pinned')
        if self._live is not None and version_hash == self._live.version_hash:
            return tr('modifications.versions.status.live')
        if self._is_unavailable(version_hash, version):
            return tr('modifications.versions.status.unavailable')
        if version_hash in self._installed and not self._is_too_old(version):
            return tr('modifications.versions.status.installed')
        return self._join_text(version)

    def _tooltip_text(self, version_hash: str, version: str) -> str:
        if self._is_unavailable(version_hash, version):
            return tr('modifications.versions.unavailable_tooltip')
        if self._is_too_old(version):
            return tr('modifications.versions.too_old_tooltip')
        if self._is_joinable(version):
            return tr('modifications.versions.joinable_tooltip')
        return ''

    def _populate(self, deployments: Sequence[Deployment]) -> None:
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(deployments))
        for row, deployment in enumerate(deployments):
            cells = (
                TupleSortItem(version_sort_key(deployment.version), deployment.version),
                QTableWidgetItem(deployment.version_hash),
                _deployed_item(deployment),
                QTableWidgetItem(self._status_text(deployment.version_hash, deployment.version)),
            )
            tooltip = self._tooltip_text(deployment.version_hash, deployment.version)
            for column, item in enumerate(cells):
                item.setData(_HASH_ROLE, deployment.version_hash)
                item.setToolTip(tooltip)
                self._table.setItem(row, column, item)
        self._table.setSortingEnabled(True)
        self._status.setText(
            tr_count(len(deployments), 'count.roblox_build.one', 'count.roblox_build.other')
        )
        style_text(self._status, tone='muted')
        self._filter_rows(self._search.text())

    # Selection

    def _filter_rows(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in range(self._table.rowCount()):
            version = self._table.item(row, _COLUMN_VERSION)
            build = self._table.item(row, _COLUMN_BUILD)
            haystack = ' '.join(item.text() for item in (version, build) if item is not None)
            self._table.setRowHidden(row, bool(needle) and needle not in haystack.casefold())

    def _row_choice(self) -> tuple[str, str] | None:
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return None
        row = rows[0].row()
        build = self._table.item(row, _COLUMN_BUILD)
        version = self._table.item(row, _COLUMN_VERSION)
        if build is None:
            return None
        return build.text(), version.text() if version is not None else ''

    def _manual_choice(self) -> tuple[str, str] | None:
        text = self._manual.text().strip()
        if not text:
            return None
        version_hash = normalise_version_hash(text)
        if version_hash is None:
            return None
        # A typed build is listed when the history knows it, so it keeps its version
        for row in range(self._table.rowCount()):
            build = self._table.item(row, _COLUMN_BUILD)
            version = self._table.item(row, _COLUMN_VERSION)
            if build is not None and build.text() == version_hash:
                return version_hash, version.text() if version is not None else ''
        return version_hash, ''

    def _choice(self) -> tuple[str, str] | None:
        if self._manual.text().strip():
            return self._manual_choice()
        return self._row_choice()

    def _update_accept_button(self) -> None:
        choice = self._choice()
        unavailable = choice is not None and self._is_unavailable(*choice)
        self._accept_button.setEnabled(choice is not None and not unavailable)
        self._accept_button.setToolTip(
            tr('modifications.versions.unavailable_tooltip') if unavailable else ''
        )

    def _on_selection_changed(self) -> None:
        has_row = self._row_choice() is not None
        self._copy_button.setEnabled(has_row)
        if has_row and self._manual.text():
            self._manual.clear()
        self._update_accept_button()

    def _on_manual_changed(self, text: str) -> None:
        if text.strip():
            self._table.clearSelection()
        valid = not text.strip() or normalise_version_hash(text) is not None
        self._manual.setToolTip('' if valid else tr('modifications.versions.browser.invalid_hash'))
        style_text(self._manual, tone=None if valid else 'error')
        self._update_accept_button()

    def _copy_hash(self) -> None:
        choice = self._row_choice()
        clipboard = QApplication.clipboard()
        if choice is not None:
            clipboard.setText(choice[0])

    def _on_item_double_clicked(self, _item: QTableWidgetItem) -> None:
        self._accept_selection()

    def _accept_selection(self) -> None:
        choice = self._choice()
        if choice is None or self._is_unavailable(*choice):
            return
        self.selected_hash, self.selected_version = choice
        self.accept()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        self._closed = True
        super().closeEvent(event)

    @override
    def done(self, arg__1: int) -> None:
        self._closed = True
        super().done(arg__1)
