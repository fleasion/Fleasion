"""The Account Manager keeps, selects and launches the accounts the user sees in its list."""

from __future__ import annotations

import json
import os
import threading
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Literal
from unittest.mock import Mock

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from fleasion.gui import rando_stuff_tab as module
from fleasion.gui.rando_stuff_tab import RandoStuffTab
from fleasion.gui.unreadable_files import UnreadableFileNotice
from fleasion.proxy.addons import profile_picture_spoofer
from fleasion.proxy.addons.profile_picture_spoofer import ProfilePictureSpoofer
from fleasion.proxy.flow import FlowResponse, ProxyFlow
from fleasion.utils.roblox import accounts

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

PLACE, OTHER = '222', '999'
JOB = '31c26527-4db5-4d36-80c7-b58fa772fc2a'
JOB_2 = '41c26527-4db5-4d36-80c7-b58fa772fc2a'
_PRIVATE_SERVER_LINK = f'https://www.roblox.com/games/{PLACE}/x?privateServerLinkCode=a'


class _Tab(RandoStuffTab):
    """The tab without its network lookups."""

    def _check_cookies_on_boot(self) -> None:
        pass

    def _resolve_current_user(self) -> None:
        pass

    def check_cookies(self) -> None:
        super()._check_cookies_on_boot()
        QApplication.processEvents()

    def find_signed_in_user(self) -> None:
        super()._resolve_current_user()
        QApplication.processEvents()

    def use_profile_pictures(self, spoofer: ProfilePictureSpoofer) -> None:
        self._proxy_master = SimpleNamespace(profile_picture_spoofer=spoofer)

    def names(self) -> list[str]:
        return [self._account_list.item(row).text() for row in range(self._account_list.count())]

    def switch_to(self, row: int) -> None:
        self._account_list.setCurrentRow(row)
        self._on_switch_account()

    def add(self) -> None:
        self._on_add_account()

    def change_cookie(self, row: int) -> None:
        self._change_cookie(row)

    def remove(self, row: int) -> None:
        self._remove_account(row)

    def finish_import(self, username: str, cookie: str) -> None:
        self._finish_browser_import(username, cookie, 'Chrome')

    def selected_text(self) -> str:
        return self._selected_label.text()

    def remember_server(self, place_id: str, access_code: str) -> None:
        self._place_id_input.setText(place_id)
        self._access_code_input.setText(access_code)

    def rejoin(self) -> None:
        self._on_rejoin_clicked()

    def launch(self, link: str, job_id: str = '', subplace_id: str = '') -> None:
        self._launch_account_thread('cookie', 'user', link, job_id, subplace_id)

    def captured_job(self, place_id: str) -> str:
        return self._game_jobs.get(place_id, '')

    def notices(self) -> list[str]:
        labels = self.findChildren(UnreadableFileNotice)
        return [label.text() for label in labels if label.isVisible()]

    def blacklist(self, place_id: str, mode: Literal['block', 'stall']) -> None:
        self._subplace_blacklisted_ids = {place_id}
        self._set_subplace_block_mode(mode, checked=True)

    def unblock_for_a_moment(self) -> None:
        self._on_subplace_unblock_for_5s()

    def toggle_multi_instance(self, enabled: bool) -> None:
        self._on_multi_instance_toggled(enabled)

    def picked_row(self) -> int:
        return self._account_list.currentRow()


def _decrypt(stored: str) -> str:
    return stored.removeprefix('enc:')


@pytest.fixture(autouse=True)
def accounts_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / 'accounts.json'
    monkeypatch.setattr(module, 'ACCOUNTS_FILE', path)
    monkeypatch.setattr(module, '_encrypt_cookie', 'enc:{}'.format)
    monkeypatch.setattr(module, '_decrypt_cookie', _decrypt)
    yes = QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, 'question', Mock(return_value=yes))
    monkeypatch.setattr(QMessageBox, 'information', Mock())
    monkeypatch.setattr(module, '_is_rosemary_client', lambda: True)
    monkeypatch.setattr(module, 'IS_LINUX', True)
    monkeypatch.setattr(module, 'IS_WINDOWS', False)
    monkeypatch.setattr(module, 'IS_MACOS', False)
    return path


def _save(path: Path, *names: str) -> None:
    path.write_text(json.dumps([{'username': name, 'cookie': f'enc:{name}'} for name in names]))


@pytest.fixture
def new_tab() -> Iterator[Callable[[], _Tab]]:
    app = QApplication.instance() or QApplication([])
    tabs: list[_Tab] = []

    def build() -> _Tab:
        tabs.append(_Tab())
        return tabs[-1]

    yield build
    for widget in tabs:
        widget.deleteLater()
    app.processEvents()


def _wait_for(done: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if done():
            return True
        time.sleep(0.005)
    return False


def _answer_dialog(monkeypatch: pytest.MonkeyPatch, username: str, cookie: str) -> None:
    """Fill in the dialog that asks for a cookie."""
    dialog = SimpleNamespace(
        exec=lambda: QDialog.DialogCode.Accepted,
        set_ok_label=Mock(),
        result_username=username,
        result_cookie=cookie,
    )
    monkeypatch.setattr(module, 'AddAccountDialog', Mock(return_value=dialog))


#
# The accounts file
#


@pytest.mark.parametrize('content', ['[{"username": "Old"', '{"username": "Old"}', '["Old"]'])
def test_adding_an_account_keeps_an_unreadable_accounts_file(
    content: str,
    accounts_file: Path,
    new_tab: Callable[[], _Tab],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accounts_file.write_text(content)
    tab = new_tab()
    assert tab.names() == []
    assert accounts_file.read_text() == content

    _answer_dialog(monkeypatch, 'New', 'new')
    tab.add()
    tab.add()

    assert [entry['username'] for entry in json.loads(accounts_file.read_text())] == ['New', 'New']
    kept = [path for path in accounts_file.parent.iterdir() if path != accounts_file]
    assert [path.read_text() for path in kept] == [content]


def test_an_unreadable_accounts_file_is_explained_once(
    accounts_file: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    accounts_file.write_text('[{"username": "Old"')
    assert not new_tab().notices()

    # Nobody has seen it yet, as that tab was never opened
    tab = new_tab()
    tab.show()
    (notice,) = tab.notices()
    assert 'accounts.json.unreadable-' in notice
    assert str(accounts_file.parent) in notice
    assert 'Old' not in notice

    # Saving renames the file, which the notice already allows for
    _answer_dialog(monkeypatch, 'New', 'new')
    accounts_file.with_name('copy').write_text(accounts_file.read_text())
    tab.add()
    assert tab.notices() == [notice]
    assert len(list(accounts_file.parent.glob('accounts.json.unreadable-*'))) == 1

    accounts_file.with_name('copy').replace(accounts_file)
    reopened = new_tab()
    reopened.show()
    assert reopened.names() == []
    assert reopened.notices() == []


def _deny_reads(monkeypatch: pytest.MonkeyPatch, path: Path) -> Callable[[], None]:
    """Refuse to read one file, as when another program has it locked."""
    real_read, denied = Path.read_text, [True]

    def read_text(self: Path, *args: str | None, **kwargs: str | None) -> str:
        if self == path and denied:
            raise PermissionError(13, 'locked')
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_text)
    return denied.clear


def test_accounts_locked_for_a_moment_are_kept_with_the_new_one(
    accounts_file: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(accounts_file, 'One', 'Two')
    content = accounts_file.read_text()
    allow_reads = _deny_reads(monkeypatch, accounts_file)
    tab = new_tab()
    assert tab.names() == []

    # The file is still good, so nothing may replace or move it
    _answer_dialog(monkeypatch, 'Two', 'fresh')
    tab.add()
    assert tab.names() == ['Two']
    allow_reads()
    assert accounts_file.read_text() == content
    assert list(accounts_file.parent.iterdir()) == [accounts_file]

    _answer_dialog(monkeypatch, 'New', 'new')
    tab.add()
    saved = {entry['username']: entry['cookie'] for entry in json.loads(accounts_file.read_text())}
    assert saved == {'One': 'enc:One', 'Two': 'enc:fresh', 'New': 'enc:new'}
    assert sorted(tab.names()) == ['New', 'One', 'Two']
    assert tab.names()[tab.picked_row()] == 'New'
    assert list(accounts_file.parent.iterdir()) == [accounts_file]


def test_saving_accounts_makes_other_parts_read_them_again(
    accounts_file: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(accounts_file, 'One')

    def stores() -> list[accounts.LoginStore]:
        entries = json.loads(accounts_file.read_text())
        return [
            accounts.LoginStore('Fleasion', partial(_decrypt, entry['cookie'])) for entry in entries
        ]

    unchecked = accounts.LoginCheck(accounts.LoginStatus.UNCHECKED)
    pool = accounts.AccountPool(stores, lambda _cookie: unchecked)
    monkeypatch.setattr(accounts, 'pool', pool)
    assert [login.cookie for login in pool.logins()] == ['One']

    _answer_dialog(monkeypatch, 'One', 'fresh')
    new_tab().change_cookie(0)
    assert [login.cookie for login in pool.logins()] == ['fresh']


@pytest.mark.parametrize('saved', [True, False])
def test_readable_or_missing_accounts_need_no_notice(
    saved: bool, accounts_file: Path, new_tab: Callable[[], _Tab]
) -> None:
    if saved:
        _save(accounts_file, 'One')
    tab = new_tab()
    tab.show()
    assert tab.notices() == []


#
# The selected account
#


def test_a_new_cookie_is_used_for_the_selected_account(
    accounts_file: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(accounts_file, 'One', 'Two')
    tab = new_tab()
    tab.switch_to(0)
    assert tab.selected_launch_account_cookie() == 'One'

    _answer_dialog(monkeypatch, 'Renamed', 'fresh')
    tab.change_cookie(1)
    assert tab.selected_launch_account_cookie() == 'One'

    tab.change_cookie(0)
    assert tab.selected_launch_account_cookie() == 'fresh'
    assert 'Renamed' in tab.selected_text()


def test_importing_a_browser_login_updates_the_selected_account(
    accounts_file: Path, new_tab: Callable[[], _Tab]
) -> None:
    _save(accounts_file, 'One', 'Two')
    tab = new_tab()
    tab.switch_to(0)
    tab.finish_import('One', 'fresh')
    assert tab.selected_launch_account_cookie() == 'fresh'


def test_a_removed_account_is_no_longer_selected(
    accounts_file: Path, new_tab: Callable[[], _Tab]
) -> None:
    _save(accounts_file, 'One', 'Two')
    tab = new_tab()
    announced: list[str] = []
    tab.selected_account_changed.connect(announced.append)
    tab.switch_to(1)

    tab.remove(0)
    assert tab.selected_launch_account_cookie() == 'Two'

    tab.remove(0)
    assert tab.selected_launch_account_cookie() is None
    assert 'Two' not in tab.selected_text()
    assert announced == ['Two', '']


def test_profile_pictures_stop_following_a_removed_account(
    accounts_file: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    user_ids = {'One': '1', 'Two': '2'}
    monkeypatch.setattr(
        profile_picture_spoofer, '_selected_account_user_id', user_ids.__getitem__
    )
    spoofer = ProfilePictureSpoofer()
    _save(accounts_file, 'One', 'Two')
    tab = new_tab()
    tab.use_profile_pictures(spoofer)

    tab.switch_to(0)
    assert _wait_for(lambda: spoofer.current_user_id() == '1')
    tab.remove(0)
    assert spoofer.current_user_id() is None

    # Roblox itself is signed in as somebody else, until an account is selected again
    response = SimpleNamespace(status_code=200, json=lambda: {'id': 3, 'name': 'Three'})
    monkeypatch.setattr(module, 'get_roblosecurity', Mock(return_value='client'))
    monkeypatch.setattr(module, '_authenticated_user_response', Mock(return_value=response))
    tab.find_signed_in_user()
    assert spoofer.current_user_id() == '3'
    assert 'Three' in tab.selected_text()

    tab.switch_to(0)
    assert _wait_for(lambda: spoofer.current_user_id() == '2')
    tab.find_signed_in_user()
    assert spoofer.current_user_id() == '2'


def test_reopening_the_dashboard_keeps_the_picked_account(
    accounts_file: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_picture_spoofer, '_selected_account_user_id', {'Two': '2'}.get)
    response = SimpleNamespace(status_code=200, json=lambda: {'id': 1, 'name': 'One'})
    monkeypatch.setattr(module, 'get_roblosecurity', Mock(return_value='client'))
    monkeypatch.setattr(module, '_authenticated_user_response', Mock(return_value=response))
    spoofer = ProfilePictureSpoofer()
    _save(accounts_file, 'One', 'Two')

    tab = new_tab()
    tab.use_profile_pictures(spoofer)
    tab.find_signed_in_user()
    assert spoofer.current_user_id() == '1'
    tab.switch_to(1)
    assert _wait_for(lambda: spoofer.current_user_id() == '2')

    # Closing the dashboard deletes the tab, and Roblox keeps its own login
    reopened = new_tab()
    reopened.use_profile_pictures(spoofer)
    reopened.find_signed_in_user()
    assert spoofer.current_user_id() == '2'

    # Removing another account changes nothing, removing this one does
    reopened.remove(0)
    assert spoofer.current_user_id() == '2'
    reopened.remove(0)
    assert spoofer.current_user_id() is None


@pytest.mark.parametrize('status', [429, 503])
def test_an_account_roblox_did_not_check_is_not_called_expired(
    status: int,
    accounts_file: Path,
    new_tab: Callable[[], _Tab],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _save(accounts_file, 'Busy', 'Expired', 'Good')
    codes = {'Busy': status, 'Expired': 401, 'Good': 200}

    def answer(cookie: str) -> SimpleNamespace:
        return SimpleNamespace(status_code=codes[cookie])

    monkeypatch.setattr(module, '_authenticated_user_response', answer)
    tab = new_tab()
    tab.check_cookies()

    busy, expired, good = tab.names()
    assert 'Busy' in busy
    assert 'could not be checked' in busy
    assert str(status) in busy
    assert expired == 'Expired! Right click to update.'
    assert good == 'Good'


def test_accounts_changed_during_the_startup_check_keep_their_own_result(
    accounts_file: Path, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(accounts_file, 'First', 'Expired', 'Good')
    tab = new_tab()

    def answer(cookie: str) -> SimpleNamespace:
        if cookie == 'First':
            tab.remove(0)
        return SimpleNamespace(status_code=401 if cookie == 'Expired' else 200)

    monkeypatch.setattr(module, '_authenticated_user_response', answer)
    tab.check_cookies()

    first, second = tab.names()
    assert first != 'Expired'
    assert second == 'Good'


#
# Redirected joins
#


def _flow(place_id: str, path: str = '/v1/join-game', attempt: str = 'attempt') -> ProxyFlow:
    return ProxyFlow(
        f'POST {path} HTTP/1.1'.encode(),
        {b'content-type': b'application/json'},
        json.dumps({'placeId': int(place_id), 'gameJoinAttemptId': attempt}).encode(),
        'gamejoin.roblox.com',
    )


def _path(tab: _Tab, flow: ProxyFlow) -> str:
    tab.request(flow)
    return flow.request.url.removeprefix('https://gamejoin.roblox.com')


def _answer(tab: _Tab, flow: ProxyFlow, **body: object) -> None:
    flow.response = FlowResponse(b'HTTP/1.1 200 OK', json.dumps(body).encode())
    tab.response(flow)
    QApplication.processEvents()


class _Clock:
    """Stands in for the time module, and only moves on when told to."""

    time = staticmethod(time.time)

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, _seconds: float) -> None:
        """Return at once."""


def _launches(monkeypatch: pytest.MonkeyPatch, *, succeed: bool) -> tuple[Mock, _Clock]:
    launch, clock = Mock(return_value=succeed), _Clock()
    monkeypatch.setattr(module, 'launch_as_standard_user', launch)
    monkeypatch.setattr(module, '_find_roblox_exe', lambda: '/player')
    monkeypatch.setattr(module, 'get_auth_ticket', Mock(return_value=None))
    monkeypatch.setattr(module, '_is_rosemary_client', lambda: False)
    monkeypatch.setattr(module, '_linux_client_display_name', lambda: 'Client')
    monkeypatch.setattr(module, 'time', clock)
    return launch, clock


def test_a_rejoin_that_did_not_launch_leaves_later_joins_alone(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=False)
    tab = new_tab()
    tab.remember_server(PLACE, 'code')
    tab.rejoin()
    assert _path(tab, _flow(PLACE)) == '/v1/join-game'


def test_a_rejoin_only_redirects_a_join_of_its_own_place(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.remember_server(PLACE, 'code')
    tab.rejoin()
    assert _path(tab, _flow(OTHER, attempt='other')) == '/v1/join-game'
    assert _path(tab, _flow(PLACE)) == '/v1/join-reserved-game'


def test_a_pending_job_only_redirects_a_join_of_its_own_place(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.launch(PLACE, JOB)

    assert _path(tab, _flow(OTHER)) == '/v1/join-game'

    flow = _flow(PLACE)
    assert _path(tab, flow) == '/v1/join-game-instance'
    assert json.loads(flow.request.content)['gameId'] == JOB
    assert _path(tab, _flow(PLACE)) == '/v1/join-game'


@pytest.mark.parametrize('next_link', ['', PLACE, OTHER])
def test_a_pending_job_ends_with_the_next_launch(
    next_link: str, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.launch(PLACE, JOB)
    monkeypatch.setattr(module, 'get_auth_ticket', Mock(return_value='ticket'))
    tab.launch(next_link)
    assert _path(tab, _flow(PLACE)) == '/v1/join-game'


def test_a_pending_job_ends_with_a_failed_launch(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=False)
    tab = new_tab()
    tab.launch(PLACE, JOB)
    assert _path(tab, _flow(PLACE)) == '/v1/join-game'


@pytest.mark.parametrize(('minutes', 'path'), [(4, '/v1/join-reserved-game'), (6, '/v1/join-game')])
def test_a_rejoin_that_never_reached_roblox_is_forgotten(
    minutes: int, path: str, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clock = _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.remember_server(PLACE, 'code')
    tab.rejoin()
    clock.now += minutes * 60
    assert _path(tab, _flow(PLACE)) == path


@pytest.mark.parametrize(('minutes', 'path'), [(4, '/v1/join-game-instance'), (6, '/v1/join-game')])
def test_a_job_that_never_reached_roblox_is_forgotten(
    minutes: int, path: str, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clock = _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.launch(PLACE, JOB)
    clock.now += minutes * 60
    assert _path(tab, _flow(PLACE)) == path


@pytest.mark.parametrize('minutes', [4, 6])
def test_a_launch_that_never_reached_roblox_leaves_later_joins_alone(
    minutes: int, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clock = _launches(monkeypatch, succeed=True)
    monkeypatch.setattr(module, '_preseed_root_place_for_subplace', Mock(return_value=True))
    tab = new_tab()
    tab.launch(PLACE, subplace_id=OTHER)
    clock.now += minutes * 60

    flow = _flow(OTHER)
    tab.request(flow)
    assert ('isTeleport' in json.loads(flow.request.content)) is (minutes == 4)
    _answer(tab, flow, status=2, jobId=JOB)
    assert tab.captured_job(OTHER) == (JOB if minutes == 4 else '')


def test_a_join_without_a_place_leaves_the_launch_waiting(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    monkeypatch.setattr(module, '_preseed_root_place_for_subplace', Mock(return_value=True))
    tab = new_tab()
    tab.launch(PLACE, subplace_id=OTHER)

    listed = _flow(OTHER)
    listed.request.raw_content = b'[]'
    tab.request(listed)
    _answer(tab, listed, status=2)

    flow = _flow(OTHER)
    tab.request(flow)
    assert json.loads(flow.request.content)['isTeleport'] is True


def test_job_capture_ends_with_the_next_launch(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.launch(PLACE)
    tab.launch('')
    flow = _flow(PLACE)
    tab.request(flow)
    _answer(tab, flow, status=2, jobId=JOB)
    assert tab.captured_job(PLACE) == ''


@pytest.mark.parametrize('job_id', ['', JOB])
@pytest.mark.parametrize('link', ['', PLACE, _PRIVATE_SERVER_LINK])
@pytest.mark.parametrize('login_written', [True, False])
def test_windows_never_launches_as_another_account(
    link: str,
    job_id: str,
    login_written: bool,
    new_tab: Callable[[], _Tab],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch, _ = _launches(monkeypatch, succeed=True)
    warned = Mock()
    monkeypatch.setattr(QMessageBox, 'warning', warned)
    monkeypatch.setattr(module, 'IS_WINDOWS', True)
    tab = new_tab()
    failure = None if login_written else RuntimeError('locked')
    monkeypatch.setattr(tab, '_write_cookie_to_dat', Mock(side_effect=failure))

    tab.launch(link, job_id)
    QApplication.processEvents()
    assert launch.called is login_written
    assert warned.called is not login_written
    assert _path(tab, _flow(PLACE)) == (
        '/v1/join-game-instance' if login_written and link == PLACE and job_id else '/v1/join-game'
    )


def test_the_job_is_captured_once_roblox_stops_waiting(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.launch(PLACE)
    _answer(tab, _flow(PLACE), status=0, jobId=None)
    _answer(tab, _flow(PLACE), status=1, jobId=None)
    _answer(tab, _flow(PLACE), status=2, jobId=JOB)
    assert tab.captured_job(PLACE) == JOB

    # The next join wasn't started from here
    _answer(tab, _flow(PLACE), status=2, jobId=JOB_2)
    assert tab.captured_job(PLACE) == JOB


def test_the_job_of_another_place_is_not_captured(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.launch(PLACE)
    _answer(tab, _flow(OTHER), status=2, jobId=JOB_2)
    _answer(tab, _flow(PLACE), status=2, jobId=JOB)
    assert tab.captured_job(PLACE) == JOB


def test_job_capture_ends_when_the_join_is_refused(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    _launches(monkeypatch, succeed=True)
    tab = new_tab()
    tab.launch(PLACE)
    _answer(tab, _flow(PLACE), status=12, jobId=None)
    _answer(tab, _flow(PLACE), status=2, jobId=JOB)
    assert tab.captured_job(PLACE) == ''


#
# Multi-instance launching
#


def test_a_quick_off_and_on_leaves_one_multi_instance_loop(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, 'IS_WINDOWS', True)
    looking, look = threading.Event(), threading.Event()

    def pids(_self: object) -> set[int]:
        looking.set()
        look.wait(5)
        return set()

    monkeypatch.setattr(_Tab, '_get_roblox_pids', pids)
    tab = new_tab()
    before = set(threading.enumerate())
    tab.toggle_multi_instance(enabled=True)
    assert looking.wait(5)

    # The first loop is busy, so it can't see that it was told to stop
    tab.toggle_multi_instance(enabled=False)
    tab.toggle_multi_instance(enabled=True)
    first, second = set(threading.enumerate()) - before
    look.set()
    first.join(1)
    second.join(1)
    assert [first.is_alive(), second.is_alive()].count(True) == 1

    tab.toggle_multi_instance(enabled=False)
    first.join(5)
    second.join(5)
    assert not first.is_alive()
    assert not second.is_alive()


def test_turning_multi_instance_off_stops_a_busy_handle_search(
    new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, 'IS_WINDOWS', True)
    searched: list[int] = []
    search_ends = threading.Event()

    def search(_self: _Tab, pid: int) -> bool:
        searched.append(pid)
        search_ends.wait(5)
        return False

    monkeypatch.setattr(_Tab, '_get_roblox_pids', Mock(return_value={1, 2}))
    monkeypatch.setattr(_Tab, '_scan_and_close_singleton', search)
    tab = new_tab()
    before = set(threading.enumerate())
    tab.toggle_multi_instance(enabled=True)
    assert _wait_for(lambda: {1, 2} <= set(searched))
    searching = set(threading.enumerate()) - before
    assert len(searching) == 3

    # Turning it on again must not revive the search that was told to stop
    tab.toggle_multi_instance(enabled=False)
    tab.toggle_multi_instance(enabled=True)
    search_ends.set()
    for thread in searching:
        thread.join(5)
    assert not any(thread.is_alive() for thread in searching)
    tab.toggle_multi_instance(enabled=False)


#
# The subplace blacklist
#


@pytest.mark.parametrize(('mode', 'status'), [('block', 12), ('stall', 1)])
@pytest.mark.parametrize('path', ['/v1/join-game', '/v1/join-reserved-game', '/v1/join-private-game'])
def test_a_blacklisted_place_cannot_be_joined(
    path: str, mode: Literal['block', 'stall'], status: int, new_tab: Callable[[], _Tab]
) -> None:
    tab = new_tab()
    tab.blacklist(PLACE, mode)

    blocked = _flow(PLACE, path)
    tab.request(blocked)
    assert blocked.drop_request
    assert json.loads(blocked.drop_body)['status'] == status

    allowed = _flow(OTHER, path)
    tab.request(allowed)
    assert not allowed.drop_request

    tab.unblock_for_a_moment()
    unblocked = _flow(PLACE, path)
    tab.request(unblocked)
    assert not unblocked.drop_request


@pytest.mark.parametrize('blacklisted', [True, False])
def test_fleasions_own_private_join_follows_the_blacklist(
    blacklisted: bool, new_tab: Callable[[], _Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    launched: list[str] = []

    def dispatch(uri: str, **_kwargs: object) -> bool:
        launched.append(uri)
        return True

    tab = new_tab()
    tab.blacklist(PLACE if blacklisted else JOB, 'block')
    monkeypatch.setattr(module, '_find_roblox_exe', Mock(return_value='roblox'))
    monkeypatch.setattr(module, '_get_access_code', Mock(return_value='access'))
    monkeypatch.setattr(module, '_preseed_root_place_for_subplace', Mock(return_value=True))
    monkeypatch.setattr(tab, '_get_launch_auth_ticket', Mock(return_value='ticket'))
    monkeypatch.setattr(tab, '_dispatch_authenticated_ticket_uri', dispatch)
    tab.launch(f'https://www.roblox.com/games/{OTHER}/x?privateServerLinkCode=link', '', PLACE)
    assert len(launched) == 1

    join = _flow(PLACE, '/v1/join-private-game')
    tab.request(join)
    assert join.drop_request is blacklisted
    if not blacklisted:
        assert json.loads(join.request.content)['isTeleport'] is True
