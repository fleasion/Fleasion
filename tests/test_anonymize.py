import getpass
from pathlib import Path

import pytest

from fleasion.utils import anonymize


@pytest.fixture(autouse=True)
def user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(anonymize, 'USER_HOME', Path('/home/John Smith'))
    monkeypatch.setattr(anonymize, 'LOCAL_APPDATA', Path('/home/John Smith'))
    monkeypatch.setattr(getpass, 'getuser', lambda: 'max')
    monkeypatch.delenv('TEMP', raising=False)


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        (r'C:\Users\John Smith\AppData', r'C:\Users\User\AppData'),
        (r"'C:\\Users\\John Smith\\AppData'", r"'C:\\Users\\User\\AppData'"),
        (r'c:\users\JOHN SMITH is missing', r'c:\users\User is missing'),
        ('file:///C:/Users/John%20Smith/a', 'file:///C:/Users/User/a'),
        ('/run/media/max, /home/max', '/run/media/User, /home/User'),
        ('/home/maxine/max connections', '/home/maxine/User connections'),
        ('max connections: 16', 'max connections: 16'),
    ],
)
def test_the_users_name_is_replaced_only_in_paths(text: str, expected: str) -> None:
    assert anonymize.anonymize_paths(text) == expected


def test_shortened_and_elevated_account_names_are_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(anonymize, 'LOCAL_APPDATA', Path('/home/jane/AppData/Local'))
    monkeypatch.setenv('TEMP', '/home/JOHNSM~1/AppData/Local/Temp')
    text = '/home/JOHNSM~1/AppData /home/jane/AppData'
    assert anonymize.anonymize_paths(text) == '/home/User/AppData /home/User/AppData'


def test_folders_beside_a_home_at_the_root_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(anonymize, 'USER_HOME', Path('/root'))
    monkeypatch.setattr(anonymize, 'LOCAL_APPDATA', Path('/root'))
    monkeypatch.setenv('TEMP', '/tmp')
    assert anonymize.anonymize_paths('/root/a /tmp/b') == '/User/a /tmp/b'


def test_a_missing_account_name_leaves_the_home_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_name() -> str:
        raise OSError

    monkeypatch.setattr(getpass, 'getuser', no_name)
    assert anonymize.anonymize_paths('/home/John Smith/a') == '/home/User/a'
