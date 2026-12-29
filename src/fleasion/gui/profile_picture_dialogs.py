"""Dialogs for the Profile Pictures table: importing friends and previewing a picture."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
lazy import requests

from fleasion.localization import tr
from fleasion.utils.qt.jobs import Jobs
from fleasion.utils.roblox.auth import get_roblosecurity
from fleasion.utils.roblox.users import FriendsPrivateError, fetch_friends, find_user

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleasion.utils.roblox.users import RobloxUser


class FriendImportDialog(QDialog):
    """Loads one user's friends and lets the person choose which to add."""

    def __init__(
        self,
        query: str,
        cookie: str | None,
        existing_ids: set[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._existing_ids = existing_ids
        self._jobs = Jobs(self)
        self.setWindowTitle(tr('ui.gui.modifications_tab.pfp_import_friends'))
        self.resize(460, 520)

        layout = QVBoxLayout(self)
        self.status_label = QLabel(tr('ui.gui.modifications_tab.pfp_friends_loading'))
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self._search = QLineEdit()
        self._search.setPlaceholderText(tr('ui.gui.modifications_tab.pfp_friends_search'))
        self._search.textChanged.connect(self._filter)
        layout.addWidget(self._search)

        self.friend_list = QListWidget()
        self.friend_list.itemChanged.connect(self._update_ok)
        layout.addWidget(self.friend_list)

        select_row = QHBoxLayout()
        for label, state in (
            (tr('ui.gui.modifications_tab.pfp_friends_select_all'), Qt.CheckState.Checked),
            (tr('ui.gui.modifications_tab.pfp_friends_select_none'), Qt.CheckState.Unchecked),
        ):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, s=state: self._set_all(s))
            select_row.addWidget(button)
        select_row.addStretch()
        layout.addLayout(select_row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok_button.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._jobs.run(lambda: self._load(query, cookie), self.show_friends, self._show_error)

    @staticmethod
    def _load(query: str, cookie: str | None) -> list[RobloxUser]:
        user = find_user(query)
        if user is None:
            msg = tr('ui.gui.modifications_tab.pfp_friends_no_user', name=query)
            raise ValueError(msg)
        # Roblox refuses friends lists to signed-out visitors, so without a saved
        # account, or if its cookie has expired, ask as the Roblox client's user
        for load_cookie in (lambda: cookie, get_roblosecurity):
            if not (viewer := load_cookie()):
                continue
            try:
                return fetch_friends(user.user_id, viewer)
            except FriendsPrivateError as exc:
                msg = tr('ui.gui.modifications_tab.pfp_friends_private', name=user.name)
                raise ValueError(msg) from exc
            except requests.HTTPError as exc:
                if exc.response is None or exc.response.status_code != 401:
                    raise
        msg = tr('ui.gui.modifications_tab.pfp_friends_sign_in')
        raise ValueError(msg)

    def show_friends(self, friends: list[RobloxUser]) -> None:
        """Fill the list, leaving out friends the table already has."""
        for friend in friends:
            if friend.user_id in self._existing_ids:
                continue
            label = f'{friend.display_name} (@{friend.name})'
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, friend)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.friend_list.addItem(item)
        if count := self.friend_list.count():
            status = tr('ui.gui.modifications_tab.pfp_friends_found', count=count)
        elif friends:
            status = tr('ui.gui.modifications_tab.pfp_friends_all_added')
        else:
            status = tr('ui.gui.modifications_tab.pfp_friends_none')
        self.status_label.setText(status)
        self._update_ok()

    def _show_error(self, error: str) -> None:
        self.status_label.setText(error)

    def _items(self) -> list[QListWidgetItem]:
        return [self.friend_list.item(row) for row in range(self.friend_list.count())]

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for item in self._items():
            item.setHidden(needle not in item.text().casefold())

    def _set_all(self, state: Qt.CheckState) -> None:
        # Only what the search shows, so a filtered choice leaves the rest alone
        for item in self._items():
            if not item.isHidden():
                item.setCheckState(state)

    def _update_ok(self) -> None:
        self._ok_button.setEnabled(bool(self.selected_friends()))

    def selected_friends(self) -> list[RobloxUser]:
        return [
            item.data(Qt.ItemDataRole.UserRole)
            for item in self._items()
            if item.checkState() == Qt.CheckState.Checked
        ]

    @override
    def done(self, arg__1: int) -> None:
        self._jobs.advance()
        super().done(arg__1)


class ProfilePicturePreviewDialog(QDialog):
    """Shows a replacement picture beside the player's current avatar."""

    def __init__(
        self,
        name: str,
        load_replacement: Callable[[], bytes] | None,
        load_original: Callable[[], bytes] | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._jobs = Jobs(self)
        self.setWindowTitle(tr('ui.gui.modifications_tab.preview_value', value0=name))
        self.resize(500, 460)

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        for title, load in (
            (tr('ui.gui.modifications_tab.modification'), load_replacement),
            (tr('ui.gui.modifications_tab.original'), load_original),
        ):
            tabs.addTab(self._image_page(load), title)
        layout.addWidget(tabs)

    def _image_page(self, load: Callable[[], bytes] | None) -> QLabel:
        no_data = tr('ui.gui.modifications_tab.no_data_available')
        label = QLabel(no_data if load is None else tr('ui.cache.cache_viewer.loading'))
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if load is None:
            return label

        def show(data: bytes) -> None:
            pixmap = QPixmap()
            if not data or not pixmap.loadFromData(data):
                label.setText(no_data)
                return
            label.setPixmap(
                pixmap.scaled(
                    420,
                    360,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

        self._jobs.run(load, show, lambda _error: label.setText(no_data))
        return label

    @override
    def done(self, arg__1: int) -> None:
        self._jobs.advance()
        super().done(arg__1)
