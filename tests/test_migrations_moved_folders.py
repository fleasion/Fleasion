"""Folders from older versions move to their place in the settings folder at startup."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from fleasion.app.migrations import (
    _moved_folders as moved_folders,  # pyright: ignore[reportPrivateUsage]
)


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """An old scraper cache holding an index, and where it belongs."""
    old = tmp_path / 'settings' / 'FleasionNT' / 'Cache'
    new = tmp_path / 'settings' / 'ScraperCache'
    monkeypatch.setattr(moved_folders, '_MOVED_FOLDERS', {old: new})
    old.mkdir(parents=True)
    (old / 'index.json').write_text('old', encoding='utf-8')
    return old, new


@pytest.mark.parametrize('new_exists', [False, True])
def test_a_folder_moves_and_leaves_no_empty_parent(
    folders: tuple[Path, Path], *, new_exists: bool
) -> None:
    old, new = folders
    if new_exists:
        new.mkdir()

    moved_folders.move_old_folders()
    moved_folders.move_old_folders()

    assert (new / 'index.json').read_text(encoding='utf-8') == 'old'
    assert not old.parent.exists()


def test_a_parent_with_other_files_stays(folders: tuple[Path, Path]) -> None:
    old, new = folders
    other = old.parent / 'other.txt'
    other.touch()

    moved_folders.move_old_folders()

    assert new.is_dir()
    assert other.is_file()


def test_neither_folder_is_touched_when_both_hold_files(folders: tuple[Path, Path]) -> None:
    old, new = folders
    new.mkdir()
    (new / 'index.json').write_text('new', encoding='utf-8')

    moved_folders.move_old_folders()

    assert (old / 'index.json').read_text(encoding='utf-8') == 'old'
    assert (new / 'index.json').read_text(encoding='utf-8') == 'new'


def test_a_folder_on_another_drive_is_copied(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = folders

    def _other_drive(_old: Path, _new: Path) -> None:
        raise OSError(errno.EXDEV, 'Invalid cross-device link')

    monkeypatch.setattr(Path, 'rename', _other_drive)
    monkeypatch.setattr('os.rename', _other_drive)

    moved_folders.move_old_folders()

    assert (new / 'index.json').read_text(encoding='utf-8') == 'old'
    assert not old.exists()


def test_a_folder_in_use_stays_whole_for_another_try(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = folders

    def _in_use(_old: Path, _new: Path) -> None:
        raise PermissionError(errno.EACCES, 'The folder is in use')

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'rename', _in_use)
        with pytest.raises(PermissionError):
            moved_folders.move_old_folders()

    assert (old / 'index.json').is_file()
    assert not new.exists()

    # The app makes the new folder before the next launch
    new.mkdir()
    moved_folders.move_old_folders()
    assert (new / 'index.json').is_file()
