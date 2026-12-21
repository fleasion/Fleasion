"""Every Roblox login this computer has, and which of them Roblox still accepts.

A login is the ``.ROBLOSECURITY`` value of one signed-in account. Logins expire
and get signed out without the file they are stored in changing, so a stored
login says little until Roblox was asked about it.

Web requests only need some account that works, so they fall back to the pool
when Roblox itself is signed out. Anything that acts as the player in the
running client must not, because that is a different account.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final, cast

lazy import requests

from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.linux.clients.rosemary import PLAYER_COOKIE_FILENAME
from fleasion.utils.logging import log_buffer
from fleasion.utils.paths import CONFIG_DIR, USER_HOME
from fleasion.utils.security.secure_tokens import decrypt_token
lazy from fleasion.utils.linux import desktop as platform_linux
lazy from fleasion.utils.linux.clients import butter, quadra
lazy from fleasion.utils.macos.rosemary import home as macos_rosemary_home

from . import auth

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

ACCOUNTS_FILE: Final = CONFIG_DIR / 'accounts.json'
"""The accounts saved in Fleasion's Account Manager."""

ACCOUNTS_KEY_FILE: Final = CONFIG_DIR / 'accounts.key'

_AUTHENTICATED_USER_URL: Final = 'https://users.roblox.com/v1/users/authenticated'

_STORES_TTL_SECONDS: Final = 5.0
"""How long the stores' contents are reused before they are read again."""

_ACCEPTED_TTL_SECONDS: Final = 30 * 60.0
"""How long an accepted login is trusted before Roblox is asked again."""

_RECHECK_SECONDS: Final = 60.0
"""How often the stores are searched for a login that wasn't there before."""


class LoginStatus(StrEnum):
    """What Roblox last said about a login."""

    UNCHECKED = 'unchecked'
    """Roblox hasn't been asked, or couldn't be reached."""

    ACCEPTED = 'accepted'
    """The login works and belongs to a known user."""

    REJECTED = 'rejected'
    """The login expired or was signed out, and never works again."""


@dataclass(frozen=True, slots=True)
class LoginCheck:
    """Roblox's answer about one login."""

    status: LoginStatus
    username: str = ''


@dataclass(frozen=True, slots=True)
class LoginStore:
    """One place a login is stored.

    Parameters
    ----------
    source
        Name of the place shown to the user, such as the client's name.
    read
        Returns the stored login, or None when nobody is signed in there.
    """

    source: str
    read: Callable[[], str | None]


@dataclass(frozen=True, slots=True)
class Login:
    """A login found in one of the stores."""

    source: str
    cookie: str = field(repr=False)
    status: LoginStatus = LoginStatus.UNCHECKED
    username: str = ''


@dataclass(frozen=True, slots=True)
class _Answer:
    check: LoginCheck
    at: float


class AccountPool:
    """The logins found on this machine, most preferred first.

    Parameters
    ----------
    stores
        Lists the places to look, in order of preference.
    ask
        Asks Roblox about one login. It returns an unchecked result when Roblox
        couldn't be reached, which leaves an earlier answer in place.
    """

    def __init__(
        self, stores: Callable[[], Iterable[LoginStore]], ask: Callable[[str], LoginCheck]
    ) -> None:
        self._stores = stores
        self._ask = ask
        self._lock = threading.Lock()
        self._answers: dict[str, _Answer] = {}
        self._found: tuple[tuple[str, str], ...] = ()
        self._read_at: float | None = None
        self._check_soon = threading.Event()
        self._stopped = False

    def forget_stores(self) -> None:
        """Read the stores again next time, because one of them just changed."""
        with self._lock:
            self._read_at = None

    def _read_stores(self) -> tuple[tuple[str, str], ...]:
        with self._lock:
            if self._read_at is not None and time.monotonic() - self._read_at < _STORES_TTL_SECONDS:
                return self._found

        # Read outside the lock, since a second reader at worst repeats the work
        found = tuple(
            (store.source, cookie) for store in self._stores() if (cookie := store.read())
        )
        with self._lock:
            self._found = found
            self._read_at = time.monotonic()
        return found

    def logins(self) -> tuple[Login, ...]:
        """Return every stored login, including the ones that stopped working."""
        found = self._read_stores()
        with self._lock:
            checks = {cookie: answer.check for cookie, answer in self._answers.items()}
        unchecked = LoginCheck(LoginStatus.UNCHECKED)
        return tuple(
            Login(source, cookie, check.status, check.username)
            for source, cookie in found
            for check in (checks.get(cookie, unchecked),)
        )

    def is_rejected(self, cookie: str) -> bool:
        with self._lock:
            answer = self._answers.get(cookie)
        return answer is not None and answer.check.status is LoginStatus.REJECTED

    def best(self) -> Login | None:
        """Return the login to use, preferring one Roblox is known to accept."""
        usable = [login for login in self.logins() if login.status is not LoginStatus.REJECTED]
        return min(usable, key=lambda login: login.status is not LoginStatus.ACCEPTED, default=None)

    def check(self) -> tuple[Login, ...]:
        """Ask Roblox about each login it hasn't answered for lately, then return them all."""
        for cookie in dict.fromkeys(cookie for _source, cookie in self._read_stores()):
            self.check_login(cookie)
        return self.logins()

    def check_login(self, cookie: str) -> LoginStatus:
        """Return what Roblox says about one login, asking only if it hasn't answered lately."""
        now = time.monotonic()
        with self._lock:
            answer = self._answers.get(cookie)
        if answer is not None and (
            answer.check.status is LoginStatus.REJECTED or now - answer.at < _ACCEPTED_TTL_SECONDS
        ):
            return answer.check.status

        check = self._ask(cookie)
        if check.status is not LoginStatus.UNCHECKED:
            with self._lock:
                self._answers[cookie] = _Answer(check, now)
        return check.status

    #
    # Keeping it checked
    #

    def start(self) -> None:
        """Check the logins now, and from then on whenever a new one appears."""
        threading.Thread(target=self._run, daemon=True, name='fleasion-account-pool').start()

    def stop(self) -> None:
        self._stopped = True
        self._check_soon.set()

    def check_soon(self) -> None:
        """Check the logins now instead of at the next regular time."""
        self._check_soon.set()

    def _run(self) -> None:
        reported = ''
        while not self._stopped:
            self._check_soon.clear()
            try:
                logins = self.check()
            except (OSError, RuntimeError, ValueError) as exc:
                log_buffer.log('Auth', f'Could not check Roblox accounts: {type(exc).__name__}')
            else:
                found = ', '.join(
                    f'{login.username or login.status} ({login.source})' for login in logins
                )
                if found != reported:
                    log_buffer.log('Auth', f'Roblox accounts found: {found or "none"}')
                    reported = found
            self._check_soon.wait(_RECHECK_SECONDS)


#
# Where logins are stored
#


def _linux_stores() -> Iterator[LoginStore]:
    """Yield the selected client's login, the other clients', then those of unused prefixes."""
    stores: dict[Path, LoginStore] = {}
    selected = platform_linux.recent_selected_linux_client_installation()
    for installation in sorted(
        platform_linux.linux_client_installations(),
        key=lambda item: selected is None or item.key != selected.key,
    ):
        provider = auth.LINUX_LOCAL_AUTH_PROVIDERS_BY_KEY.get(installation.key)
        if provider is not None:
            path = provider.cookie_path(installation)
            read = partial(provider.read_roblosecurity, path)
            stores.setdefault(path, LoginStore(installation.display_name, read))

    bottles = butter.bottles(USER_HOME, os.environ)
    rosemary = auth.LINUX_LOCAL_AUTH_PROVIDERS_BY_KEY[LinuxClientKey.ROSEMARY]
    for name, prefix in (
        *quadra.prefixes(USER_HOME, os.environ),
        *((f'Butter: {bottle.name}', bottle.prefix) for bottle in bottles),
    ):
        path = prefix.cookie_store(USER_HOME)
        read = partial(rosemary.read_roblosecurity, path)
        stores.setdefault(path, LoginStore(name, read))
    yield from (store for path, store in stores.items() if path.is_file())


def managed_player_login() -> str | None:
    """Return the login of the macOS Player that Fleasion runs through Rosemary."""
    home = macos_rosemary_home.managed_home_directory()
    path = home / 'Library' / 'Cookies' / PLAYER_COOKIE_FILENAME
    # Fleasion creates the file empty, before anyone has signed in
    if not path.is_file() or path.stat().st_size == 0:
        return None
    rosemary = auth.LINUX_LOCAL_AUTH_PROVIDERS_BY_KEY[LinuxClientKey.ROSEMARY]
    return rosemary.read_roblosecurity(path)


def _saved_stores() -> Iterator[LoginStore]:
    """Yield the accounts saved in the Account Manager."""
    try:
        entries: object = json.loads(ACCOUNTS_FILE.read_text(encoding='utf-8'))
    except OSError, UnicodeError, ValueError:
        return
    if not isinstance(entries, list):
        return
    for entry in cast('list[object]', entries):
        account = auth.as_json_object(entry)
        cookie = account.get('cookie') if account is not None else None
        if isinstance(cookie, str) and cookie:
            yield LoginStore('Fleasion', partial(decrypt_token, cookie, ACCOUNTS_KEY_FILE))


def _stores() -> Iterator[LoginStore]:
    if sys.platform.startswith('linux'):
        yield from _linux_stores()
    elif sys.platform == 'darwin':
        yield LoginStore('Roblox', managed_player_login)
    else:
        for path in auth.roblox_cookie_files():
            yield LoginStore('Roblox', partial(auth.get_roblosecurity, path))

    yield from _saved_stores()
    if (browser := auth.known_browser_login()) is not None:
        source, cookie = browser
        yield LoginStore(source, lambda: cookie)


def _ask_roblox(cookie: str) -> LoginCheck:
    unknown = LoginCheck(LoginStatus.UNCHECKED)
    session = requests.Session()
    session.trust_env = False
    session.cookies.set('.ROBLOSECURITY', cookie, domain='.roblox.com')
    try:
        response = session.get(_AUTHENTICATED_USER_URL, timeout=10)
        if response.status_code == requests.codes.unauthorized:
            return LoginCheck(LoginStatus.REJECTED)
        if response.status_code != requests.codes.ok:
            return unknown
        user = auth.as_json_object(response.json())
    except requests.RequestException, ValueError:
        return unknown
    return LoginCheck(LoginStatus.ACCEPTED, str(user.get('name') or '') if user else '')


pool: Final = AccountPool(_stores, _ask_roblox)
"""The logins of this computer, shared by everything that needs one."""
