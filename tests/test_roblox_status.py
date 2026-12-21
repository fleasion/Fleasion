"""Settings says which Roblox was found, what Auto means and who is signed in."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtWidgets import QApplication, QComboBox

from fleasion.gui.roblox_status import (
    LinuxClients,
    LinuxClientStatus,
    accounts_text,
)
from fleasion.utils.linux.client_registry import (
    LINUX_CLIENTS,
    QUADRA_CLIENT,
    LinuxClientInstallation,
)
from fleasion.utils.paths import USER_HOME
from fleasion.utils.roblox.accounts import Login, LoginStatus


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
