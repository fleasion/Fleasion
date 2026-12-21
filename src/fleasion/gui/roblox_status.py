"""What Fleasion found on this computer: the Roblox it uses and who is signed in."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, override

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from fleasion.localization import tr
from fleasion.utils import log_buffer, run_in_thread
from fleasion.utils.linux.client_keys import ROSEMARY_CLIENT_KEYS
from fleasion.utils.paths import USER_HOME
from fleasion.utils.roblox import accounts, installs
from fleasion.widgets.text import style_text
lazy from fleasion.utils.linux import client_registry as linux_clients, desktop as platform_linux

if TYPE_CHECKING:
    from pathlib import Path, PurePath

    from PySide6.QtGui import QHideEvent, QShowEvent
    from PySide6.QtWidgets import QComboBox

    from fleasion.utils.linux.client_registry import LinuxClientInstallation

_REFRESH_MS: Final = 4000


def display_path(path: PurePath) -> str:
    """Shorten a path inside the user's home folder."""
    return str('~' / path.relative_to(USER_HOME)) if path.is_relative_to(USER_HOME) else str(path)


def accounts_text(logins: tuple[accounts.Login, ...]) -> str:
    """List every account once, with all the places it is signed in."""
    if not logins:
        return tr('settings.roblox.accounts_none')
    places: dict[str, list[str]] = {}
    for login in logins:
        match login.status:
            case accounts.LoginStatus.ACCEPTED:
                account = login.username
            case accounts.LoginStatus.REJECTED:
                account = tr('settings.roblox.account_signed_out')
            case accounts.LoginStatus.UNCHECKED:
                account = tr('settings.roblox.account_unchecked')
        sources = places.setdefault(account, [])
        if login.source not in sources:
            sources.append(login.source)
    found = ', '.join(f'{account} ({", ".join(sources)})' for account, sources in places.items())
    return tr('settings.roblox.accounts', accounts=found)


class _Status[T](QWidget):
    """A line about Roblox and one about its accounts, looked up again while visible.

    The lookup runs on a daemon thread rather than a ``QThread``, so closing
    the window never has to wait for it.
    """

    _found = Signal(int, object, object)

    def __init__(self) -> None:
        super().__init__()
        self._generation = 0
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.roblox = QLabel()
        self.accounts = QLabel()
        for label in (self.roblox, self.accounts):
            label.setWordWrap(True)
            style_text(label, tone='muted')
            layout.addWidget(label)

        self._found.connect(self._on_found)
        self._timer = QTimer(self)
        self._timer.setInterval(_REFRESH_MS)
        self._timer.timeout.connect(self._start_lookup)

    def look_up(self) -> T:
        """Look for Roblox, off the GUI thread."""
        raise NotImplementedError

    def show_found(self, found: T) -> None:
        """Show what `look_up` returned."""
        raise NotImplementedError

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    @override
    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._timer.stop()

    def refresh(self) -> None:
        """Look everything up again, dropping results that predate a changed setting."""
        self._generation += 1
        self._busy = False
        self._start_lookup()
        accounts.pool.check_soon()

    def _start_lookup(self) -> None:
        if self._busy:
            return
        self._busy = True
        generation = self._generation

        @run_in_thread
        def work() -> None:
            found = logins = None
            try:
                found, logins = self.look_up(), accounts.pool.logins()
            except (OSError, RuntimeError, ValueError) as exc:
                log_buffer.log('Launcher', f'Could not look up the installed Roblox: {exc}')
            # The window can be gone by now
            with contextlib.suppress(RuntimeError):
                self._found.emit(generation, found, logins)

        work()

    def _on_found(
        self, generation: int, found: T, logins: tuple[accounts.Login, ...] | None
    ) -> None:
        if generation != self._generation:
            return
        self._busy = False
        if logins is not None:
            self.show_found(found)
            self.accounts.setText(accounts_text(logins))


#
# Windows and macOS
#

type _Installs = tuple[installs.InstalledRoblox | None, tuple[installs.InstalledRoblox, ...]]


class RobloxStatus(_Status[_Installs]):
    """Says which Roblox Fleasion starts, and what else is installed."""

    @override
    def look_up(self) -> _Installs:
        return installs.find_installed_roblox()

    @override
    def show_found(self, found: _Installs) -> None:
        started, others = found
        text = (
            tr('settings.roblox.starts', client=started.name, folder=display_path(started.build))
            if started is not None
            else tr('settings.roblox.not_found')
        )
        if others:
            # A second official copy is only told apart by where it is
            names = ', '.join(
                copy.name if copy.name != installs.OFFICIAL_NAME else display_path(copy.build)
                for copy in others
            )
            text += '\n' + tr('settings.roblox.others', clients=names)
        self.roblox.setText(text)


#
# Linux
#


@dataclass(frozen=True, slots=True)
class LinuxClients:
    """The Linux clients found at one moment."""

    installed: frozenset[str]
    running: frozenset[str]
    selected: LinuxClientInstallation | None
    """The client Fleasion works with, whatever the setting says."""

    prefix: Path | None
    """The selected client's Rosemary prefix, if it has one."""


class LinuxClientStatus(_Status[LinuxClients]):
    """Explains the client setting, and marks the clients in its selector.

    Parameters
    ----------
    selector
        The combo box whose items carry client keys, with ``auto`` among them.
    """

    changed = Signal(object)
    """Emitted with the `LinuxClients` whenever they were looked up again."""

    def __init__(self, selector: QComboBox) -> None:
        super().__init__()
        self._selector = selector
        self._names = {
            str(selector.itemData(index)): selector.itemText(index)
            for index in range(selector.count())
        }

    @override
    def look_up(self) -> LinuxClients:
        installations = platform_linux.linux_client_installations()
        selected = platform_linux.get_selected_linux_client_installation()
        prefix = None
        if selected is not None and selected.key in ROSEMARY_CLIENT_KEYS:
            prefix = linux_clients.rosemary_prefix_configuration(selected)
        return LinuxClients(
            installed=frozenset(item.key for item in installations),
            running=frozenset(linux_clients.find_running_client_starts(installations)),
            selected=selected,
            prefix=prefix[0] if prefix is not None else None,
        )

    @override
    def show_found(self, found: LinuxClients) -> None:
        selected = found.selected
        for index in range(self._selector.count()):
            key = str(self._selector.itemData(index))
            name = self._names[key]
            chosen = self._selector.currentIndex() == index

            # Auto, and Rosemary when a launcher provides it, stand for another client
            if chosen and selected is not None and selected.key != key:
                name = f'{name} ({selected.display_name})'
            elif key in found.running:
                name = tr('settings.linux_client.option_running', client=name)
            elif key not in {'auto', *found.installed}:
                name = tr('settings.linux_client.option_missing', client=name)
            if self._selector.itemText(index) != name:
                self._selector.setItemText(index, name)

        if not found.installed:
            text = tr('settings.linux_client.not_found')
        elif selected is None:
            name = self._names[str(self._selector.currentData())]
            text = tr('settings.linux_client.selected_missing', client=name)
        elif found.prefix is None:
            text = tr('settings.linux_client.using', client=selected.display_name)
        else:
            text = tr(
                'settings.linux_client.using_prefix',
                client=selected.display_name,
                prefix=display_path(found.prefix),
            )
        self.roblox.setText(text)
        self.changed.emit(found)
