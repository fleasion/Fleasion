"""Privacy-safe per-app home for the macOS Rosemary guest."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from fleasion.utils.macos.rosemary import home as macos_rosemary_home
from fleasion.utils.macos.rosemary import launcher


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


def test_optional_auth_leaves_empty_jar_for_manual_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(macos_rosemary_home, 'CONFIG_DIR', tmp_path / 'fleasion')
    home = macos_rosemary_home.prepare_managed_home(host_home=tmp_path / 'host')
    jar = home / 'Library/Cookies/com.roblox.RobloxPlayer.cookies.tsv'
    assert jar.read_bytes() == b''
    assert stat.S_IMODE(jar.stat().st_mode) == 0o600
