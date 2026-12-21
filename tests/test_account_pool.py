"""The account pool skips dead logins and stands in for a signed-out client."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from fleasion.utils.roblox import accounts, auth as roblox_auth
from fleasion.utils.roblox.accounts import AccountPool, LoginCheck, LoginStatus, LoginStore

if TYPE_CHECKING:
    from pathlib import Path

UNCHECKED = LoginCheck(LoginStatus.UNCHECKED)
REJECTED = LoginCheck(LoginStatus.REJECTED)


def _pool(logins: dict[str, str | None], answers: dict[str, LoginCheck]) -> AccountPool:
    return AccountPool(
        lambda: [LoginStore(source, lambda cookie=cookie: cookie) for source, cookie in logins.items()],
        lambda cookie: answers.get(cookie, UNCHECKED),
    )


def test_best_login_is_the_first_until_roblox_was_asked() -> None:
    pool = _pool(
        {'Stud': None, 'Sober': 'dead', 'Nutmeg': 'unknown', 'Quadra': 'good'},
        {'dead': REJECTED, 'good': LoginCheck(LoginStatus.ACCEPTED, 'builder')},
    )
    first = pool.best()
    assert first is not None
    assert first.source == 'Sober'

    checked = pool.check()
    assert [(login.source, login.status, login.username) for login in checked] == [
        ('Sober', LoginStatus.REJECTED, ''),
        ('Nutmeg', LoginStatus.UNCHECKED, ''),
        ('Quadra', LoginStatus.ACCEPTED, 'builder'),
    ]
    best = pool.best()
    assert best is not None
    assert best.source == 'Quadra'
    assert pool.is_rejected('dead')
    assert 'good' not in repr(checked)


def test_known_answers_are_not_asked_for_again_and_survive_an_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(accounts.time, 'monotonic', lambda: now[0])
    answers = {'dead': REJECTED, 'good': LoginCheck(LoginStatus.ACCEPTED, 'builder')}
    asked: list[str] = []

    def ask(cookie: str) -> LoginCheck:
        asked.append(cookie)
        return answers.get(cookie, UNCHECKED)

    pool = AccountPool(
        lambda: [LoginStore('Sober', lambda: 'dead'), LoginStore('Quadra', lambda: 'good')], ask
    )
    pool.check()
    pool.check()
    assert asked == ['dead', 'good']

    answers.clear()
    now[0] += 3600
    pool.check()
    assert asked == ['dead', 'good', 'good']
    best = pool.best()
    assert best is not None
    assert best.status is LoginStatus.ACCEPTED


def test_changed_store_is_read_again_when_told() -> None:
    logins: dict[str, str | None] = {'Sober': 'old'}
    pool = _pool(logins, {})
    assert [login.cookie for login in pool.logins()] == ['old']
    logins['Sober'] = 'new'
    assert [login.cookie for login in pool.logins()] == ['old']
    pool.forget_stores()
    assert [login.cookie for login in pool.logins()] == ['new']


@pytest.mark.skipif(not roblox_auth.sys.platform.startswith('linux'), reason='Linux clients only')
def test_signed_out_client_borrows_a_login_only_for_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own: list[str | None] = [None]

    class Provider:
        def read_roblosecurity(self, _path: Path) -> str | None:
            return own[0]

    def no_browser(**_kwargs: object) -> tuple[None, str]:
        return None, ''

    monkeypatch.setattr(
        roblox_auth, '_selected_linux_local_auth_candidate', lambda: (Provider(), tmp_path)
    )
    monkeypatch.setattr(roblox_auth, '_discover_platform_roblosecurity', no_browser)
    pool = _pool({'Quadra': 'dead', 'Sober': 'good'}, {'dead': REJECTED})
    monkeypatch.setattr(accounts, 'pool', pool)

    pool.check()
    assert roblox_auth.get_roblosecurity() == 'good'
    assert roblox_auth.get_roblosecurity(selected_client_only=True) is None

    own[0] = 'own'
    assert roblox_auth.get_roblosecurity() == 'own'
    assert roblox_auth.get_roblosecurity(selected_client_only=True) == 'own'

    # A login Roblox turned down is no better than none
    own[0] = 'dead'
    assert roblox_auth.get_roblosecurity() == 'good'
    assert roblox_auth.get_roblosecurity(selected_client_only=True) is None
