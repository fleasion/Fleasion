"""Which stored login is used, and what happens when it can't be read, written or chosen."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Never, cast
from unittest.mock import Mock

import pytest

from fleasion.app.dialogs import auth as auth_dialogs
from fleasion.utils.roblox import accounts, auth as roblox_auth
from fleasion.utils.roblox.accounts import AccountPool, LoginCheck, LoginStatus
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.app.tray import SystemTray


class _Browser:
    """A fake Firefox whose stored Roblox login can change."""

    def __init__(self) -> None:
        self.login = 'old-login'
        self.reads = 0

    def cookies(self, **_kwargs: object) -> list[SimpleNamespace]:
        self.reads += 1
        return [
            SimpleNamespace(
                name='.ROBLOSECURITY', value=self.login, domain='.roblox.com', expires=None
            )
        ]


@pytest.fixture
def rejected(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The logins Roblox turned down."""
    dead: set[str] = set()
    pool = AccountPool(
        lambda: (),
        lambda cookie: LoginCheck(
            LoginStatus.REJECTED if cookie in dead else LoginStatus.ACCEPTED
        ),
    )
    monkeypatch.setattr(accounts, 'pool', pool)
    return dead


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> _Browser:
    fake = _Browser()
    monkeypatch.setattr(roblox_auth, '_BROWSER_COOKIE_CACHE', None)
    monkeypatch.setattr(roblox_auth, '_BROWSER_COOKIE_SOURCE', '')
    monkeypatch.setattr(roblox_auth, '_BROWSER_AUTO_DISCOVERY_ATTEMPTED', False)
    monkeypatch.setattr(roblox_auth, '_SUCCESSFUL_COOKIE_PATH', None)
    loaders = [('Firefox', fake.cookies)]
    monkeypatch.setattr(roblox_auth, '_browser_cookie_loaders', Mock(return_value=loaders))
    monkeypatch.setattr(roblox_auth, '_iter_user_profile_cookie_candidates', list)
    monkeypatch.setattr(roblox_auth, '_selected_linux_local_auth_candidate', lambda: None)
    monkeypatch.setattr(accounts, 'managed_player_login', lambda: None)
    monkeypatch.setattr(roblox_auth, '_get_configured_macos_auth_source', lambda: '')
    monkeypatch.setattr(roblox_auth, '_roblox_authenticated_status', Mock(return_value=200))
    return fake


#
# Browser logins
#


@pytest.mark.usefixtures('browser')
def test_a_login_roblox_turned_down_is_not_sent_again(rejected: set[str]) -> None:
    assert roblox_auth.validate_roblosecurity_for_import('old-login') == (True, 'HTTP 200')

    rejected.add('old-login')
    accounts.pool.check_login('old-login')
    valid, reason = roblox_auth.validate_roblosecurity_for_import('old-login')
    assert not valid
    assert reason == 'already rejected'


def test_linux_browser_login_never_stands_in_for_the_selected_client(
    browser: _Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(roblox_auth.sys, 'platform', 'linux')

    for keychain in (False, True):
        cookie = roblox_auth.get_roblosecurity(
            selected_client_only=True, include_keychain_browsers=keychain
        )
        assert cookie is None

    assert roblox_auth.get_roblosecurity() == browser.login


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_a_rejected_browser_login_is_read_from_the_browser_again(
    platform: str, browser: _Browser, rejected: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(roblox_auth.sys, 'platform', platform)
    assert roblox_auth.get_roblosecurity() == 'old-login'
    assert roblox_auth.get_roblosecurity() == 'old-login'
    assert browser.reads == 1

    rejected.add('old-login')
    accounts.pool.check_login('old-login')
    browser.login = 'new-login'

    assert roblox_auth.get_roblosecurity() == 'new-login'
    assert browser.reads == 2


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_a_rejected_login_still_in_the_browser_is_not_used(
    platform: str, browser: _Browser, rejected: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(roblox_auth.sys, 'platform', platform)
    assert roblox_auth.get_roblosecurity() == 'old-login'

    rejected.add('old-login')
    accounts.pool.check_login('old-login')

    for _ in range(3):
        assert roblox_auth.get_roblosecurity() is None
    assert browser.reads == 2


#
# Switching accounts on Windows
#


@pytest.mark.parametrize(('stored', 'switched'), [('.ROBLOSECURITY\told', True), ('Guest\t1', False)])
def test_windows_switch_only_succeeds_when_the_login_was_replaced(
    stored: str, switched: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / 'RobloxCookies.dat'
    path.write_text(json.dumps({'CookiesData': base64.b64encode(stored.encode()).decode()}))
    before = path.read_bytes()
    monkeypatch.setattr(roblox_auth.sys, 'platform', 'win32')

    def protect(data: bytes, *_args: object) -> bytes:
        return data

    def unprotect(data: bytes, *_args: object) -> tuple[None, bytes]:
        return None, data

    win32crypt = SimpleNamespace(CryptProtectData=protect, CryptUnprotectData=unprotect)
    monkeypatch.setattr(roblox_auth, 'win32crypt', win32crypt)

    assert roblox_auth.set_roblosecurity('new', path) is switched
    assert roblox_auth.get_roblosecurity(path) == ('new' if switched else None)
    if not switched:
        assert path.read_bytes() == before


#
# The macOS login picker
#


class _StartupCheck:
    """Runs the startup check with fake dialogs, recording what the user is shown."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, choices: list[str]) -> None:
        self.warnings = 0
        self.scheduled: list[Callable[[], None]] = []

        def warn(*_args: object) -> None:
            self.warnings += 1

        def later(_delay: int, check: Callable[[], None]) -> None:
            self.scheduled.append(check)

        def now(check: Callable[[], None]) -> Callable[[], None]:
            return check

        monkeypatch.setattr(auth_dialogs.sys, 'platform', 'darwin')
        monkeypatch.setattr(
            auth_dialogs, 'choose_macos_auth_source_on_launch', Mock(side_effect=choices)
        )
        monkeypatch.setattr(auth_dialogs, 'show_auth_cookie_unavailable_dialog', warn)
        monkeypatch.setattr(auth_dialogs, 'QTimer', SimpleNamespace(singleShot=later))
        monkeypatch.setattr(auth_dialogs, 'run_in_thread', now)
        monkeypatch.setattr(roblox_auth, 'get_roblosecurity', Mock(return_value=None))

    def run(self) -> None:
        config = config_with(macos_auth_source='Chrome')
        parent = auth_dialogs.QObject()
        auth_dialogs.schedule_startup_auth_check(config, cast('SystemTray', None), parent)
        for check in self.scheduled:
            check()


def test_exit_in_the_first_login_picker_shows_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    startup = _StartupCheck(monkeypatch, ['exiting', 'dismissed'])
    startup.run()
    assert startup.scheduled == []
    assert startup.warnings == 0


@pytest.mark.parametrize(('choice', 'warnings'), [('exiting', 0), ('dismissed', 1), ('skipped', 1)])
def test_exit_in_the_reopened_login_picker_shows_nothing_else(
    choice: str, warnings: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    startup = _StartupCheck(monkeypatch, ['already-configured', choice])
    startup.run()
    assert startup.warnings == warnings


def test_a_login_source_chosen_while_the_settings_file_is_busy_still_wakes_waiters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = config_with()
    woken: list[bool] = []

    def busy(_self: object) -> Never:
        raise PermissionError

    monkeypatch.setattr(type(config.file), '_write', busy)
    monkeypatch.setattr(roblox_auth, 'notify_auth_source_changed', lambda: woken.append(True))

    auth_dialogs.set_macos_auth_source(config, 'Chrome')

    assert woken == [True]
    assert config.settings.macos_auth_source == 'Chrome'
    assert config.file.has_pending_save
