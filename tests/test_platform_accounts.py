"""Windows and macOS skip dead logins, and use the ones Roblox and Fleasion already have."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest

from fleasion.app.dialogs import auth as auth_dialogs
from fleasion.utils.macos.rosemary import home as macos_home
from fleasion.utils.roblox import accounts, auth as roblox_auth
from fleasion.utils.roblox.accounts import AccountPool, LoginCheck, LoginStatus, LoginStore
from tests.config_fakes import config_with

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fleasion.gui.settings_tab import AppConfig


class _World:
    """A fake platform: who is signed in where, and which logins are dead."""

    def __init__(self) -> None:
        self.dead: set[str] = set()
        self.saved: list[str] = []
        self.source = ''
        self.browser: str | None = None
        self.config: AppConfig = config_with()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    world = _World()

    def ask(cookie: str) -> LoginCheck:
        dead = cookie in world.dead
        return LoginCheck(LoginStatus.REJECTED if dead else LoginStatus.ACCEPTED, cookie)

    def saved() -> list[LoginStore]:
        return [LoginStore('Fleasion', lambda cookie=cookie: cookie) for cookie in world.saved]

    def browser(**_kwargs: object) -> tuple[str | None, str]:
        return world.browser, 'Chrome'

    # The real list of stores for the faked platform
    monkeypatch.setattr(accounts, 'pool', AccountPool(accounts._stores, ask))  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(accounts, '_saved_stores', saved)
    monkeypatch.setattr(roblox_auth, '_discover_platform_roblosecurity', browser)
    monkeypatch.setattr(roblox_auth, '_get_configured_macos_auth_source', lambda: world.source)
    monkeypatch.setattr(roblox_auth, '_BROWSER_COOKIE_CACHE', None)
    monkeypatch.setattr(roblox_auth, '_SUCCESSFUL_COOKIE_PATH', None)
    return world


def _get(*, own: bool = False) -> str | None:
    accounts.pool.forget_stores()
    accounts.pool.check()
    return roblox_auth.get_roblosecurity(selected_client_only=own)


#
# Windows
#


@pytest.fixture
def windows_logins(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., None]:
    del world
    files: dict[Path, str] = {}

    def sign_in(*cookies: str) -> None:
        files.clear()
        for index, cookie in enumerate(cookies):
            path = tmp_path / f'{index}.dat'
            path.touch()
            files[path] = cookie

    monkeypatch.setattr(roblox_auth.sys, 'platform', 'win32')
    monkeypatch.setattr(
        roblox_auth,
        '_iter_user_profile_cookie_candidates',
        lambda: [('LOCALAPPDATA', path) for path in files],
    )
    monkeypatch.setattr(roblox_auth, '_get_roblosecurity_from_path', files.get)
    return sign_in


def test_windows_replaces_a_dead_login_with_a_saved_account(
    world: _World, windows_logins: Callable[..., None]
) -> None:
    windows_logins('roblox')
    world.saved = ['saved']
    assert _get() == 'roblox'

    # Found once before, so this also covers the remembered cookie file
    world.dead = {'roblox'}
    accounts.pool.__init__(accounts._stores, accounts.pool._ask)  # pyright: ignore[reportPrivateUsage]
    assert _get() == 'saved'
    assert _get(own=True) is None

    windows_logins('signed-in-again')
    assert _get() == 'signed-in-again'
    assert _get(own=True) == 'signed-in-again'


def test_windows_tries_the_next_cookie_file(
    world: _World, windows_logins: Callable[..., None]
) -> None:
    windows_logins('dead', 'other-profile')
    world.dead = {'dead'}
    assert _get(own=True) == 'other-profile'


#
# macOS
#


def _sign_in_player(cookie: str) -> None:
    folder = macos_home.managed_home_directory() / 'Library/Cookies'
    folder.mkdir(parents=True, exist_ok=True)
    row = f'.ROBLOSECURITY\t{cookie}\troblox.com\t/\t1\t{int(time.time()) + 9999}\n'
    (folder / 'com.roblox.RobloxPlayer.cookies.tsv').write_text(row if cookie else '')


@pytest.fixture
def macos(world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    monkeypatch.setattr(roblox_auth.sys, 'platform', 'darwin')
    monkeypatch.setattr(macos_home, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(roblox_auth, '_iter_user_profile_cookie_candidates', list)
    return world


def test_macos_uses_the_managed_players_login(macos: _World) -> None:
    macos.browser = 'browser'
    assert _get() == 'browser'
    _sign_in_player('')
    assert _get() == 'browser'

    _sign_in_player('player')
    assert _get() == 'player'
    assert _get(own=True) == 'player'

    macos.dead = {'player'}
    accounts.pool.__init__(accounts._stores, accounts.pool._ask)  # pyright: ignore[reportPrivateUsage]
    assert _get() == 'browser'


def test_macos_browser_choice_outranks_the_player_but_can_fall_back(macos: _World) -> None:
    _sign_in_player('player')
    macos.source = 'Chrome'
    macos.browser = 'browser'
    assert _get() == 'browser'
    macos.browser = None
    assert _get() == 'player'
    # Launches sign the Player in as this account, so another one won't do
    assert _get(own=True) is None


def test_macos_only_asks_for_a_browser_when_the_player_is_signed_out(
    macos: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Asked(Exception):
        pass

    def ask_user(*_args: object) -> None:
        raise Asked

    monkeypatch.setattr(auth_dialogs, 'MacOSAuthSourceDialog', ask_user)
    monkeypatch.setattr(auth_dialogs.QApplication, 'topLevelWidgets', list)
    choose = auth_dialogs.choose_macos_auth_source_on_launch
    with pytest.raises(Asked):
        choose(macos.config)

    _sign_in_player('player')
    assert choose(macos.config) == 'already-configured'
    with pytest.raises(Asked):
        choose(macos.config, force=True)

    _sign_in_player('dead')
    macos.dead = {'dead'}
    with pytest.raises(Asked):
        choose(macos.config)
