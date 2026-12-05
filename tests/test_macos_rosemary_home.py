"""Privacy-safe per-app home for the macOS Rosemary guest."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from fleasion.utils import macos_rosemary_home
from fleasion.utils import macos_rosemary_launcher as launcher


def test_managed_home_persists_cookies_outside_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destination = tmp_path / 'fleasion'
    host = tmp_path / 'host'
    source_library = host / 'Library'
    source_library.mkdir(parents=True)
    for name in ('Roblox', 'Logs', 'Preferences'):
        (source_library / name).mkdir()
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', destination)

    home = macos_rosemary_home.prepare_managed_home(host_home=host)
    assert home == destination / 'runtimes/rosemary/home'
    assert (home / 'Library/Cookies').is_dir()
    assert (home / 'Library/Keychains').is_dir()
    assert not (home / 'Library/Cookies').is_symlink()
    for relative in ('Cookies/com.roblox.RobloxPlayer.cookies.tsv', 'Keychains/rosemary-items.tsv'):
        file = home / 'Library' / relative
        assert file.is_file()
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        assert file.stat().st_size == 0
    for directory in (home, home / 'Library', home / 'Library/Cookies', home / 'Library/Keychains'):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    for name in ('Roblox', 'Logs', 'Preferences'):
        assert (home / 'Library' / name).is_symlink()
        assert (home / 'Library' / name).resolve() == (source_library / name)
    assert not (home / 'Library/Application Support').exists()

    cookie = home / 'Library/Cookies/com.roblox.RobloxPlayer.cookies.tsv'
    cookie.write_text('synthetic test data')
    cookie.chmod(0o644)
    macos_rosemary_home.prepare_managed_home(host_home=host)
    assert cookie.read_text() == 'synthetic test data'
    assert stat.S_IMODE(cookie.stat().st_mode) == 0o600


def test_rejects_private_home_symlink(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / 'config'
    home = config / 'runtimes/rosemary/home'
    home.parent.mkdir(parents=True)
    other = tmp_path / 'elsewhere'
    other.mkdir()
    home.symlink_to(other, target_is_directory=True)
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', config)
    with pytest.raises(OSError, match='Refusing a symbolic link'):
        macos_rosemary_home.prepare_managed_home(host_home=tmp_path)
    assert not (other / 'Library').exists()


def test_rejects_unexpected_existing_mirror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / 'config'
    source = tmp_path / 'host'
    (source / 'Library/Roblox').mkdir(parents=True)
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', config)
    home = macos_rosemary_home.prepare_managed_home(host_home=source)
    expected = home / 'Library/Roblox'
    expected.unlink()
    unexpected = tmp_path / 'wrong'
    unexpected.mkdir()
    expected.symlink_to(unexpected)
    with pytest.raises(OSError, match='Unexpected Rosemary home link'):
        macos_rosemary_home.prepare_managed_home(host_home=source)


def test_rosemary_environment_redirects_home_only_for_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', tmp_path)
    old_home = os.environ.get('HOME')
    env = launcher._rosemary_environment(None, runtime_executable=tmp_path / 'bin/rosemary')
    assert env['HOME'] == str(macos_rosemary_home.managed_home_directory())
    assert env['ROSEMARY_PREFIX_HOME'] == 'host'
    assert env['ROSEMARY_PREFIX'] == str(launcher.managed_prefix_directory())
    assert os.environ.get('HOME') == old_home


def test_seed_authorized_token_uses_rosemary_format_and_keeps_other_cookies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', tmp_path / 'fleasion')
    home = macos_rosemary_home.prepare_managed_home(host_home=tmp_path / 'host')
    jar = home / 'Library/Cookies/com.roblox.RobloxPlayer.cookies.tsv'
    other = b'other-cookie\tvalue\troblox.com\t/\t1\t2000000000'
    stale = b'.ROBLOSECURITY\told-synthetic-cookie\t.roblox.com\t/\t1\t2000000000'
    jar.write_bytes(other + b'\n' + stale + b'\n')
    macos_rosemary_home.seed_roblox_session('new-synthetic-cookie')
    lines = jar.read_bytes().splitlines()
    assert lines[0] == other
    assert len(lines) == 2
    fields = lines[1].decode('utf-8').split('\t')
    assert fields[:5] == ['.ROBLOSECURITY', 'new-synthetic-cookie', '.roblox.com', '/', '1']
    assert 0 < int(fields[5])
    assert b'old-synthetic-cookie' not in jar.read_bytes()
    assert stat.S_IMODE(jar.stat().st_mode) == 0o600
    assert not list(jar.parent.glob('*.tmp'))


def test_optional_auth_leaves_empty_jar_for_manual_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', tmp_path / 'fleasion')
    home = macos_rosemary_home.prepare_managed_home(host_home=tmp_path / 'host')
    jar = home / 'Library/Cookies/com.roblox.RobloxPlayer.cookies.tsv'
    assert jar.read_bytes() == b''
    assert stat.S_IMODE(jar.stat().st_mode) == 0o600


@pytest.mark.parametrize('malformed', ['', 'bad\tvalue', 'bad\nvalue', 'bad\rvalue', 'nul\x00byte'])
def test_never_write_invalid_cookie(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, malformed: str
) -> None:
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', tmp_path / 'fleasion')
    home = macos_rosemary_home.prepare_managed_home(host_home=tmp_path / 'host')
    jar = home / 'Library/Cookies/com.roblox.RobloxPlayer.cookies.tsv'
    with pytest.raises(ValueError, match='Invalid Roblox authentication cookie'):
        macos_rosemary_home.seed_roblox_session(malformed)
    assert jar.read_bytes() == b''
