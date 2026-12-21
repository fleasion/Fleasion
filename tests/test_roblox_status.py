"""Settings says which Roblox was found, what Auto means and who is signed in."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtWidgets import QApplication, QComboBox

from fleasion.gui.roblox_status import (
    LinuxClients,
    LinuxClientStatus,
    RobloxStatus,
    accounts_text,
)
from fleasion.utils.linux.client_registry import (
    LINUX_CLIENTS,
    QUADRA_CLIENT,
    LinuxClientInstallation,
)
from fleasion.utils.paths import USER_HOME
from fleasion.utils.roblox import installs
from fleasion.utils.roblox.accounts import Login, LoginStatus
from fleasion.utils.roblox.installs import InstalledRoblox


@pytest.fixture(autouse=True)
def app() -> object:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def selector() -> QComboBox:
    combo = QComboBox()
    combo.addItem('Auto', 'auto')
    for client in LINUX_CLIENTS:
        combo.addItem(client.display_name, client.key)
    return combo


def _clients(*, installed: bool = True, selected: bool = True) -> LinuxClients:
    quadra = LinuxClientInstallation(QUADRA_CLIENT, QUADRA_CLIENT.paths(home=USER_HOME), None)
    return LinuxClients(
        installed=frozenset({'quadra', 'sober'} if installed else ()),
        running=frozenset({'sober'} if installed else ()),
        selected=quadra if selected else None,
        prefix=USER_HOME / 'prefix' if selected else None,
    )


def test_choices_say_what_is_installed(selector: QComboBox) -> None:
    status = LinuxClientStatus(selector)

    def text(key: str) -> str:
        return selector.itemText(selector.findData(key))

    # Repeated results replace the marks instead of adding to them
    for _ in range(2):
        status.show_found(_clients())
    assert text('auto') == 'Auto (Quadra)'
    assert text('quadra') == 'Quadra'
    assert text('sober') == 'Sober (running)'
    assert text('nutmeg') == 'Nutmeg (not installed)'

    selector.setCurrentIndex(selector.findData('rosemary'))
    status.show_found(_clients())
    assert text('auto') == 'Auto'
    assert text('rosemary') == 'Rosemary (Quadra)'
    assert status.roblox.text() == f'Using Quadra with the Rosemary prefix {Path("~/prefix")}'


def test_missing_choice_is_explained_and_old_results_are_dropped(selector: QComboBox) -> None:
    status = LinuxClientStatus(selector)
    selector.setCurrentIndex(selector.findData('nutmeg'))
    status.show_found(_clients(selected=False))
    assert status.roblox.text().startswith("Nutmeg isn't installed.")
    status._on_found(-1, _clients(), ())  # pyright: ignore[reportPrivateUsage]
    assert status.roblox.text().startswith("Nutmeg isn't installed.")
    status.show_found(_clients(installed=False, selected=False))
    assert status.roblox.text().startswith('No supported Roblox client')


def test_accounts_are_grouped_by_user() -> None:
    accepted = LoginStatus.ACCEPTED
    logins = (
        Login('Quadra', 'a', accepted, 'builder'),
        Login('Sober', 'b', accepted, 'builder'),
        Login('Fleasion', 'c', accepted, 'alt'),
        Login('Nutmeg', 'd', LoginStatus.REJECTED),
        Login('Stud', 'e'),
    )
    assert accounts_text(logins) == (
        'Roblox accounts: builder (Quadra, Sober), alt (Fleasion), '
        'signed out (Nutmeg), not checked yet (Stud)'
    )
    assert accounts_text(()).startswith('No Roblox account')


def test_copies_are_named_after_their_launcher() -> None:
    names = {
        r'C:\Users\a\AppData\Local\Roblox\Versions\version-1': 'Roblox',
        r'C:\Users\a\AppData\Local\Bloxstrap\Versions\version-1': 'Bloxstrap',
        r'C:\Users\a\AppData\Local\Fishstrap\Versions\WindowsPlayer': 'Fishstrap',
        r'C:\XboxGames\Roblox\Content': 'Microsoft Store',
        r'D:\Games\Portable': 'Roblox',
    }
    assert {path: InstalledRoblox.at(PureWindowsPath(path)).name for path in names} == names
    froststrap = '/Users/a/Library/Application Support/Froststrap/Versions/version-1/RobloxPlayer.app'
    assert InstalledRoblox.at(PurePosixPath(froststrap)).name == 'Froststrap'
    assert InstalledRoblox.at(PurePosixPath('/Applications/Roblox.app')).name == 'Roblox'


def test_old_builds_of_a_launcher_are_not_listed_again(monkeypatch: pytest.MonkeyPatch) -> None:
    started = Path('/local/Roblox/Versions/version-new')
    known = [
        Path('/local/Roblox/Versions/version-old'),
        Path('/local/Bloxstrap/Versions/version-1'),
        Path('/local/Bloxstrap/Versions/version-2'),
        Path('/games/Portable'),
    ]

    def player(*, quiet: bool) -> Path:
        assert quiet
        return started / 'RobloxPlayerBeta.exe'

    monkeypatch.setattr(installs.sys, 'platform', 'win32')
    monkeypatch.setattr(installs.install_dirs, 'load_saved_roblox_dirs', lambda: known)
    # The real module only imports on Windows
    windows = SimpleNamespace(resolve_roblox_player_exe_for_launch=player)
    monkeypatch.setitem(installs.__dict__, 'platform_windows', windows)
    found = installs.find_installed_roblox()
    monkeypatch.undo()

    status = RobloxStatus()
    status.show_found(found)
    assert status.roblox.text() == (
        f'Fleasion starts Roblox from {started}\nAlso installed: Bloxstrap, {known[3]}'
    )


def test_missing_roblox_still_lists_copies_fleasion_cannot_start() -> None:
    status = RobloxStatus()
    status.show_found((None, (InstalledRoblox('Froststrap', Path('/x'), Path('/x')),)))
    assert status.roblox.text() == (
        'No Roblox was found that Fleasion can start.\nAlso installed: Froststrap'
    )
