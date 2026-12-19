"""The Modifications tab's Roblox Version section: install, pin and launch Player builds.

Bootstrappers such as Bloxstrap, Fishstrap and Froststrap let players switch
channel or stay on an older Roblox build. Fleasion is not the launcher, so it
pins differently: it installs the chosen build in its own versions folder and
replaces the Player a launcher starts with the pinned build, keeping the launch
link. Env Proxy does this as it relaunches Roblox; in Hosts File mode the Roblox
monitor closes the launcher's Player and starts the pinned one.
"""

from __future__ import annotations

import contextlib
import threading
from enum import IntEnum
from typing import TYPE_CHECKING, Final, cast

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fleasion.config.types import ProxyMode
from fleasion.localization import tr
from fleasion.modifications.roblox_versions import (
    DEFAULT_CHANNEL,
    ChannelUnavailableError,
    ClientVersion,
    DeploymentClient,
    DeploymentError,
    InstallCancelledError,
    InstalledVersion,
    InstallError,
    InstallPhase,
    InstallProgress,
    VersionInstaller,
    VersionSource,
    find_installed,
    is_too_old_to_join,
    known_channels,
    list_installed_versions,
    managed_player_exe,
    normalise_channel,
    normalise_version_hash,
    refresh_channels,
    register_for_modifications,
    remove_managed_version,
    version_sort_key,
)
from fleasion.utils import is_roblox_running, launch_as_standard_user, log_buffer, open_folder
from fleasion.utils.threading import run_in_thread
from fleasion.widgets.no_wheel import DropdownComboBox
from fleasion.widgets.sortable_table import SortableTable
from fleasion.widgets.table_items import TupleSortItem
from fleasion.widgets.text import style_text
lazy from fleasion.cache.preview.content import format_size

from .roblox_version_browser import RobloxVersionBrowserDialog

if TYPE_CHECKING:
    from fleasion.config.manager import ConfigManager
    from fleasion.modifications.manager import ModificationManager
    from fleasion.widgets.text import Tone


_COLUMN_VERSION: Final = 0
_COLUMN_DOWNLOADED: Final = 1
_COLUMN_BUILD: Final = 2
_COLUMN_SOURCE: Final = 3
_COLUMN_STATUS: Final = 4
_PATH_ROLE: Final = int(Qt.ItemDataRole.UserRole) + 1
_PROGRESS_STEPS: Final = 1000


class _Status(IntEnum):
    """A build's status, in the order the list sorts them whatever the language."""

    LIVE = 0
    PINNED = 1
    OUTDATED = 2
    TOO_OLD = 3
    UNKNOWN = 4


def _status_label(status: _Status) -> str:
    return {
        _Status.LIVE: tr('modifications.versions.status.live'),
        _Status.PINNED: tr('modifications.versions.status.pinned'),
        _Status.OUTDATED: tr('modifications.versions.status.outdated'),
        _Status.TOO_OLD: tr('modifications.versions.status.too_old'),
        _Status.UNKNOWN: tr('modifications.versions.status.unknown'),
    }[status]


def _source_label(source: VersionSource) -> str:
    return {
        VersionSource.FLEASION: tr('modifications.versions.source.fleasion'),
        VersionSource.ROBLOX: tr('modifications.versions.source.roblox'),
        VersionSource.BLOXSTRAP: tr('modifications.versions.source.bloxstrap'),
        VersionSource.FISHSTRAP: tr('modifications.versions.source.fishstrap'),
        VersionSource.OTHER: tr('modifications.versions.source.other'),
    }[source]


def _downloaded_text(item: InstalledVersion) -> str:
    if item.downloaded_at is None:
        return ''
    return item.downloaded_at.astimezone().strftime('%Y-%m-%d %H:%M')


def _select_channel(combo: QComboBox, channel: str) -> None:
    """Show a channel, selecting its entry when the list has one."""
    # Selecting it also stops Qt from activating the entry again on Enter
    combo.setCurrentIndex(combo.findText(channel))
    combo.setCurrentText(channel)


class RobloxVersionSection(QWidget):
    """Browse, install, pin, launch and remove Roblox Player builds."""

    # Emitted from worker threads; Qt queues them onto the GUI thread
    _live_loaded = Signal(object)  # ClientVersion
    _live_failed = Signal(str)
    _channels_found = Signal(object)  # list[str]
    _installed_loaded = Signal(object)  # list[InstalledVersion]
    _install_progress = Signal(object)  # InstallProgress
    _install_finished = Signal(str, str, bool)  # version hash, error, cancelled

    def __init__(
        self,
        config_manager: ConfigManager | None,
        mod_manager: ModificationManager | None = None,
        parent: QWidget | None = None,
        *,
        client: DeploymentClient | None = None,
        installer: VersionInstaller | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config_manager
        self._mod_manager = mod_manager
        self._client = client or DeploymentClient()
        self._installer = installer or VersionInstaller(self._client)
        self._live: ClientVersion | None = None
        self._installed: list[InstalledVersion] = []
        self._install_cancel: threading.Event | None = None
        self._installing_hash = ''
        self._pin_after_install = False
        self._opened = False

        self.pin_toggle = QCheckBox(tr('modifications.versions.pin_toggle'))
        self.pin_toggle.setChecked(self._pin_enabled())
        self.pin_toggle.toggled.connect(self._on_pin_toggled)

        self._live_loaded.connect(self._apply_live)
        self._live_failed.connect(self._show_live_failure)
        self._channels_found.connect(self._apply_channels)
        self._installed_loaded.connect(self._apply_installed)
        self._install_progress.connect(self._apply_progress)
        self._install_finished.connect(self._on_install_finished)

        self._setup_ui()
        self._update_pinned_label()
        self._update_mode_note()

    # Settings

    def _pin_enabled(self) -> bool:
        return self._config is not None and self._config.roblox_version_pin_enabled

    def _pinned(self) -> str:
        if self._config is None:
            return ''
        return normalise_version_hash(self._config.roblox_version_pinned) or ''

    def _channel(self) -> str:
        if self._config is None:
            return DEFAULT_CHANNEL
        return normalise_channel(self._config.roblox_version_channel) or DEFAULT_CHANNEL

    def _set_pin(self, version_hash: str, *, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.roblox_version_pinned = version_hash
        self._config.roblox_version_pin_enabled = enabled
        with QSignalBlocker(self.pin_toggle):
            self.pin_toggle.setChecked(enabled)
        log_buffer.log(
            'Versions',
            f'Pinned Roblox {version_hash or "none"} ({"on" if enabled else "off"})',
        )
        self._update_pinned_label()
        self._populate_installed()

    # Layout

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        hint = QLabel(tr('modifications.versions.hint'))
        hint.setWordWrap(True)
        style_text(hint, tone='muted')
        layout.addWidget(hint)

        self._mode_note = QLabel(tr('modifications.versions.hosts_mode_note'))
        self._mode_note.setWordWrap(True)
        style_text(self._mode_note, tone='muted')
        layout.addWidget(self._mode_note)

        grid = QGridLayout()
        grid.setSpacing(8)
        grid.addWidget(QLabel(tr('modifications.versions.channel')), 0, 0)
        channel_row = QHBoxLayout()
        self._channel_combo = self._create_channel_combo()
        channel_row.addWidget(self._channel_combo)
        check_button = QPushButton(tr('modifications.versions.check'))
        check_button.clicked.connect(self._on_channel_entered)
        channel_row.addWidget(check_button)
        channel_row.addStretch()
        grid.addLayout(channel_row, 0, 1)

        grid.addWidget(QLabel(tr('modifications.versions.live_version')), 1, 0)
        self._live_label = QLabel(tr('modifications.versions.checking'))
        self._live_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(self._live_label, 1, 1)

        grid.addWidget(QLabel(tr('modifications.versions.pinned_version')), 2, 0)
        self._pinned_label = QLabel()
        self._pinned_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(self._pinned_label, 2, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        action_row = QHBoxLayout()
        self._browse_button = QPushButton(tr('modifications.versions.browse'))
        self._browse_button.clicked.connect(self._on_browse)
        self._pin_live_button = QPushButton(tr('modifications.versions.pin_live'))
        self._pin_live_button.setEnabled(False)
        self._pin_live_button.clicked.connect(self._on_pin_live)
        self._launch_button = QPushButton(tr('modifications.versions.launch'))
        self._launch_button.clicked.connect(self._on_launch)
        open_button = QPushButton(tr('modifications.versions.open_folder'))
        open_button.clicked.connect(lambda: open_folder(self._installer.root))
        action_row.addWidget(self._browse_button)
        action_row.addWidget(self._pin_live_button)
        action_row.addStretch()
        action_row.addWidget(self._launch_button)
        action_row.addWidget(open_button)
        layout.addLayout(action_row)

        self._table = SortableTable(5, _COLUMN_STATUS)
        self._table.setHorizontalHeaderLabels(
            [
                tr('modifications.versions.column.version'),
                tr('modifications.versions.column.downloaded'),
                tr('modifications.versions.column.build'),
                tr('modifications.versions.column.installed_by'),
                tr('modifications.versions.column.status'),
            ]
        )
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setMinimumHeight(140)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(_COLUMN_VERSION, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COLUMN_DOWNLOADED, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COLUMN_BUILD, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_COLUMN_SOURCE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COLUMN_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setSortingEnabled(True)
        self._table.itemSelectionChanged.connect(self._update_row_buttons)
        layout.addWidget(self._table)

        row_buttons = QHBoxLayout()
        self._pin_button = QPushButton(tr('modifications.versions.pin_selected'))
        self._pin_button.clicked.connect(self._on_pin_selected)
        self._download_button = QPushButton(tr('modifications.versions.install_selected'))
        self._download_button.setToolTip(tr('modifications.versions.install_selected_tip'))
        self._download_button.clicked.connect(self._on_download_selected)
        self._remove_button = QPushButton(tr('modifications.versions.remove_selected'))
        self._remove_button.clicked.connect(self._on_remove_selected)
        refresh_button = QPushButton(tr('modifications.versions.refresh'))
        refresh_button.clicked.connect(self.refresh)
        row_buttons.addWidget(self._pin_button)
        row_buttons.addWidget(self._download_button)
        row_buttons.addWidget(self._remove_button)
        row_buttons.addStretch()
        row_buttons.addWidget(refresh_button)
        layout.addLayout(row_buttons)

        progress_row = QHBoxLayout()
        self._progress = QProgressBar()
        self._progress.setRange(0, _PROGRESS_STEPS)
        self._progress.setTextVisible(False)
        self._cancel_button = QPushButton(tr('modifications.versions.cancel'))
        self._cancel_button.clicked.connect(self._on_cancel_install)
        progress_row.addWidget(self._progress, 1)
        progress_row.addWidget(self._cancel_button)
        self._progress_container = QWidget()
        self._progress_container.setLayout(progress_row)
        self._progress_container.setVisible(False)
        layout.addWidget(self._progress_container)

        self._status = QLabel()
        self._status.setWordWrap(True)
        self._status.setVisible(False)
        layout.addWidget(self._status)

        self._update_row_buttons()

    def _create_channel_combo(self) -> QComboBox:
        """Offer the public channels by name, and take any other typed one."""
        combo = DropdownComboBox()
        combo.addItems(known_channels())
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        # Completion would turn a typed zlive into zliveforbeta. Qt takes None, its stubs do not
        combo.setCompleter(None)  # pyright: ignore[reportArgumentType]
        # Widen to the longest channel so the list never shortens a name
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        combo.setMaximumWidth(220)
        combo.setToolTip(tr('modifications.versions.channel_tooltip'))
        _select_channel(combo, self._channel())
        combo.textActivated.connect(self._on_channel_entered)
        edit = combo.lineEdit()
        if edit is not None:
            edit.setPlaceholderText(tr('modifications.versions.channel_placeholder'))
            edit.returnPressed.connect(self._on_channel_typed)
        return combo

    def _update_mode_note(self) -> None:
        hosts_mode = self._config is not None and self._config.proxy_mode is ProxyMode.HOSTS
        self._mode_note.setVisible(hosts_mode)

    def _show_status(self, text: str, tone: Tone = 'muted') -> None:
        self._status.setText(text)
        style_text(self._status, tone=tone)
        self._status.setVisible(bool(text))

    # Loading

    def refresh(self) -> None:
        """Read the live build and the installed builds again."""
        self._load_live(self._channel())
        self._load_installed()

    def on_opened(self) -> None:
        """Read everything the first time the section is opened, so startup costs nothing."""
        # The proxy mode can change in Settings while the section is closed
        self._update_mode_note()
        if not self._opened:
            self._opened = True
            self.refresh()
            self._refresh_channels()

    @run_in_thread
    def _refresh_channels(self) -> None:
        channels = refresh_channels()
        if channels is not None:
            with contextlib.suppress(RuntimeError):
                self._channels_found.emit(channels)

    def _apply_channels(self, channels: object) -> None:
        shown = self._channel_combo.currentText()
        self._channel_combo.clear()
        self._channel_combo.addItems(cast('list[str]', channels))
        _select_channel(self._channel_combo, shown)

    @run_in_thread
    def _load_live(self, channel: str) -> None:
        try:
            live = self._client.client_version(channel)
        except ChannelUnavailableError as exc:
            message = tr('modifications.versions.channel_unavailable', channel=exc.channel)
            with contextlib.suppress(RuntimeError):
                self._live_failed.emit(message)
            return
        except DeploymentError as exc:
            with contextlib.suppress(RuntimeError):
                self._live_failed.emit(tr('modifications.versions.lookup_failed', error=exc))
            return
        with contextlib.suppress(RuntimeError):
            self._live_loaded.emit(live)

    @run_in_thread
    def _load_installed(self) -> None:
        try:
            installed = list_installed_versions()
        except OSError as exc:
            log_buffer.log('Versions', f'Could not list installed Roblox versions: {exc}')
            installed = []
        with contextlib.suppress(RuntimeError):
            self._installed_loaded.emit(installed)

    def _apply_live(self, live: object) -> None:
        if not isinstance(live, ClientVersion):
            return
        self._live = live
        self._live_label.setText(
            tr(
                'modifications.versions.live_value',
                version=live.version,
                version_hash=live.version_hash,
            )
        )
        style_text(self._live_label, tone=None)
        self._pin_live_button.setEnabled(not self._is_installing())
        self._update_pinned_label()
        self._populate_installed()

    def _show_live_failure(self, message: str) -> None:
        self._live = None
        self._live_label.setText(message)
        style_text(self._live_label, tone='error')
        self._pin_live_button.setEnabled(False)
        self._populate_installed()

    def _apply_installed(self, installed: object) -> None:
        if isinstance(installed, list):
            self._installed = cast('list[InstalledVersion]', installed)
        self._update_pinned_label()
        self._populate_installed()

    # Display

    def _version_of(self, version_hash: str) -> str:
        if self._live is not None and self._live.version_hash == version_hash:
            return self._live.version
        for item in self._installed:
            if item.version_hash == version_hash and item.version:
                return item.version
        return ''

    def _is_too_old(self, version_hash: str) -> bool:
        return self._live is not None and is_too_old_to_join(
            self._version_of(version_hash), self._live.version
        )

    def _update_pinned_label(self) -> None:
        pinned = self._pinned()
        self._pinned_label.setToolTip('')
        if not pinned:
            self._pinned_label.setText(tr('modifications.versions.none_pinned'))
            style_text(self._pinned_label, tone='muted')
        elif managed_player_exe(pinned) is None:
            self._pinned_label.setText(
                tr('modifications.versions.pinned_missing', version_hash=pinned)
            )
            style_text(self._pinned_label, tone='warning')
        elif self._is_too_old(pinned):
            self._pinned_label.setText(
                tr(
                    'modifications.versions.pinned_too_old',
                    version_hash=pinned,
                    version=self._version_of(pinned),
                )
            )
            self._pinned_label.setToolTip(tr('modifications.versions.too_old_tooltip'))
            style_text(self._pinned_label, tone='warning')
        else:
            version = self._version_of(pinned)
            self._pinned_label.setText(
                tr('modifications.versions.pinned_value', version_hash=pinned, version=version)
                if version
                else pinned
            )
            style_text(self._pinned_label, tone='success' if self._pin_enabled() else None)
        self._launch_button.setEnabled(bool(pinned) and managed_player_exe(pinned) is not None)

    def _status_of(self, item: InstalledVersion) -> _Status:
        if item.managed and item.version_hash == self._pinned():
            return _Status.PINNED
        if self._live is not None:
            if item.version_hash == self._live.version_hash:
                return _Status.LIVE
            if self._is_too_old(item.version_hash):
                return _Status.TOO_OLD
            return _Status.OUTDATED
        return _Status.UNKNOWN

    def _populate_installed(self) -> None:
        selected = self._selected()
        self._table.setSortingEnabled(False)
        self._table.clearSelection()
        self._table.setRowCount(len(self._installed))
        for row, item in enumerate(sorted(self._installed, key=self._status_of)):
            version = self._version_of(item.version_hash)
            status = self._status_of(item)
            cells = (
                TupleSortItem(version_sort_key(version), version),
                QTableWidgetItem(_downloaded_text(item)),
                QTableWidgetItem(item.version_hash),
                QTableWidgetItem(_source_label(item.source)),
                TupleSortItem((status, row), _status_label(status)),
            )
            for column, cell in enumerate(cells):
                cell.setData(_PATH_ROLE, str(item.path))
                cell.setToolTip(str(item.path))
                self._table.setItem(row, column, cell)
            if selected is not None and selected.path == item.path:
                self._table.selectRow(row)
        self._table.setSortingEnabled(True)
        self._update_row_buttons()

    def _selected(self) -> InstalledVersion | None:
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return None
        path = rows[0].data(_PATH_ROLE)
        return next((item for item in self._installed if str(item.path) == path), None)

    def _is_installing(self) -> bool:
        return self._install_cancel is not None

    def _update_row_buttons(self) -> None:
        selected = self._selected()
        busy = self._is_installing()
        managed = selected is not None and selected.managed
        in_use = (
            selected is not None and self._pin_enabled() and selected.version_hash == self._pinned()
        )
        self._pin_button.setEnabled(managed and not busy and not in_use)
        self._remove_button.setEnabled(managed and not busy)
        # Another launcher's build can be copied from the CDN into Fleasion's folder
        self._download_button.setEnabled(
            selected is not None
            and not busy
            and find_installed(self._installed, selected.version_hash, managed_only=True) is None
        )
        self._browse_button.setEnabled(not busy)
        self._pin_live_button.setEnabled(self._live is not None and not busy)

    # Actions

    def _on_channel_typed(self) -> None:
        # Qt activates a typed name itself when the list has it, letter case included
        if self._channel_combo.findText(self._channel_combo.currentText()) < 0:
            self._on_channel_entered()

    def _on_channel_entered(self) -> None:
        channel = normalise_channel(self._channel_combo.currentText())
        if channel is None:
            self._live_label.setText(tr('modifications.versions.invalid_channel'))
            style_text(self._live_label, tone='error')
            return
        _select_channel(self._channel_combo, channel)
        if self._config is not None:
            self._config.roblox_version_channel = channel
        self._live = None
        self._live_label.setText(tr('modifications.versions.checking'))
        style_text(self._live_label, tone='muted')
        self._load_live(channel)

    def _on_pin_toggled(self, checked: bool) -> None:
        pinned = self._pinned()
        if checked and (not pinned or managed_player_exe(pinned) is None):
            # Nothing usable to pin yet: choose a build instead
            with QSignalBlocker(self.pin_toggle):
                self.pin_toggle.setChecked(False)
            self._on_browse()
            return
        self._set_pin(pinned, enabled=checked)
        if checked and is_roblox_running():
            self._show_status(tr('modifications.versions.running_note'))

    def _on_browse(self) -> None:
        dialog = RobloxVersionBrowserDialog(
            self._client,
            live=self._live,
            installed=self._installed,
            pinned=self._pinned(),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.selected_hash:
            return
        self._install_and_pin(dialog.selected_hash, dialog.selected_version)

    def _on_pin_live(self) -> None:
        if self._live is not None:
            self._install_and_pin(self._live.version_hash, self._live.version)

    def _on_pin_selected(self) -> None:
        selected = self._selected()
        if selected is not None and selected.managed:
            self._set_pin(selected.version_hash, enabled=True)

    def _on_download_selected(self) -> None:
        selected = self._selected()
        if selected is not None:
            self._start_install(
                selected.version_hash, self._version_of(selected.version_hash), pin=False
            )

    def _install_and_pin(self, version_hash: str, version: str) -> None:
        if managed_player_exe(version_hash) is not None:
            self._set_pin(version_hash, enabled=True)
            if is_roblox_running():
                self._show_status(tr('modifications.versions.running_note'))
            return
        self._start_install(version_hash, version, pin=True)

    def _on_launch(self) -> None:
        pinned = self._pinned()
        exe = managed_player_exe(pinned) if pinned else None
        if exe is None or not launch_as_standard_user(exe):
            self._show_status(
                tr('modifications.versions.launch_failed', version_hash=pinned), 'error'
            )

    def _on_remove_selected(self) -> None:
        selected = self._selected()
        if selected is None or not selected.managed:
            return
        is_pinned = selected.version_hash == self._pinned()
        question = (
            tr('modifications.versions.remove_pinned_confirm', version_hash=selected.version_hash)
            if is_pinned
            else tr('modifications.versions.remove_confirm', version_hash=selected.version_hash)
        )
        answer = QMessageBox.question(
            self,
            tr('modifications.versions.remove_title'),
            question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            remove_managed_version(selected.version_hash, root=self._installer.root)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(
                self,
                tr('modifications.versions.remove_title'),
                tr(
                    'modifications.versions.remove_failed',
                    version_hash=selected.version_hash,
                    error=exc,
                ),
            )
            return
        if is_pinned:
            self._set_pin('', enabled=False)
        self._refresh_modification_dirs()
        self._load_installed()

    # Installing

    def _start_install(self, version_hash: str, version: str, *, pin: bool) -> None:
        if self._is_installing():
            return
        self._install_cancel = threading.Event()
        self._installing_hash = version_hash
        self._pin_after_install = pin
        self._progress.setValue(0)
        self._progress.setRange(0, 0)
        self._progress_container.setVisible(True)
        self._cancel_button.setEnabled(True)
        self._show_status(tr('modifications.versions.progress.manifest', version_hash=version_hash))
        self._update_row_buttons()
        self._run_install(version_hash, version, self._install_cancel)

    @run_in_thread
    def _run_install(self, version_hash: str, version: str, cancel: threading.Event) -> None:
        error = ''
        cancelled = False
        try:
            path = self._installer.install(
                version_hash,
                version=version,
                progress=self._emit_progress,
                cancel=cancel,
            )
            register_for_modifications(path)
        except InstallCancelledError:
            cancelled = True
        except InstallError as exc:
            error = str(exc)
        except OSError as exc:
            error = str(exc)
        with contextlib.suppress(RuntimeError):
            self._install_finished.emit(version_hash, error, cancelled)

    def _emit_progress(self, progress: InstallProgress) -> None:
        with contextlib.suppress(RuntimeError):
            self._install_progress.emit(progress)

    def _refresh_modification_dirs(self) -> None:
        # New builds receive the user's modifications and FastFlags
        if self._mod_manager is None:
            return
        try:
            self._mod_manager.refresh_roblox_dirs(reapply_if_changed=True)
        except (OSError, RuntimeError) as exc:
            log_buffer.log('Versions', f'Could not refresh Roblox folders: {exc}')

    def _apply_progress(self, progress: object) -> None:
        if not isinstance(progress, InstallProgress) or not self._is_installing():
            return
        version_hash = self._installing_hash
        if progress.phase is InstallPhase.DOWNLOAD and progress.total:
            self._progress.setRange(0, _PROGRESS_STEPS)
            self._progress.setValue(int(progress.done / progress.total * _PROGRESS_STEPS))
            text = tr(
                'modifications.versions.progress.download',
                version_hash=version_hash,
                done=format_size(progress.done),
                total=format_size(progress.total),
            )
        elif progress.phase is InstallPhase.EXTRACT and progress.total:
            self._progress.setRange(0, _PROGRESS_STEPS)
            self._progress.setValue(int(progress.done / progress.total * _PROGRESS_STEPS))
            text = tr(
                'modifications.versions.progress.extract',
                version_hash=version_hash,
                done=progress.done,
                total=progress.total,
            )
        elif progress.phase is InstallPhase.FINISH:
            self._progress.setRange(0, 0)
            text = tr('modifications.versions.progress.finish', version_hash=version_hash)
        else:
            self._progress.setRange(0, 0)
            text = tr('modifications.versions.progress.manifest', version_hash=version_hash)
        self._show_status(text)

    def _on_cancel_install(self) -> None:
        if self._install_cancel is not None:
            self._install_cancel.set()
            self._cancel_button.setEnabled(False)

    def _on_install_finished(self, version_hash: str, error: str, cancelled: bool) -> None:
        pin = self._pin_after_install
        self._install_cancel = None
        self._installing_hash = ''
        self._pin_after_install = False
        self._progress_container.setVisible(False)
        if not cancelled and not error:
            self._refresh_modification_dirs()
        if cancelled:
            self._show_status(tr('modifications.versions.install_cancelled'))
        elif error:
            self._show_status('')
            QMessageBox.warning(
                self,
                tr('modifications.versions.install_failed_title'),
                tr('modifications.versions.install_failed', version_hash=version_hash, error=error),
            )
        elif pin:
            self._set_pin(version_hash, enabled=True)
            self._show_status(
                tr('modifications.versions.install_pinned', version_hash=version_hash), 'success'
            )
        else:
            self._show_status(
                tr('modifications.versions.install_done', version_hash=version_hash), 'success'
            )
        self._update_row_buttons()
        self._load_installed()

    def shutdown(self) -> None:
        """Stop an install in progress, as when Fleasion closes."""
        if self._install_cancel is not None:
            self._install_cancel.set()
