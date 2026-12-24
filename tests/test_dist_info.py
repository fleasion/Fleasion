from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, cast

import pytest

from fleasion import git_info
from fleasion.dist_info import DistInfo
from fleasion.git_info import read_git_info, write_dist_info

if TYPE_CHECKING:
    from pathlib import Path

_SHA = '22b2834c0123456789abcdef0123456789abcdef'


def _git(root: Path, *arguments: str) -> str:
    identity = ('-c', 'user.name=t', '-c', 'user.email=t@example.invalid')
    command = ['git', *identity, '-c', 'commit.gpgsign=false', *arguments]
    return subprocess.run(
        command, cwd=root, check=True, capture_output=True, encoding='utf-8'
    ).stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / 'checkout'
    root.mkdir()
    _git(root, 'init', '-q')
    (root / '.gitignore').write_text('build/\n', encoding='utf-8')
    (root / 'app.py').write_text('', encoding='utf-8')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-qm', 'first')
    return root


def test_missing_file_loads_as_empty(tmp_path: Path) -> None:
    assert DistInfo.load(tmp_path / 'dist_info.json') == DistInfo()


def test_written_info_loads_back(tmp_path: Path) -> None:
    dist_info = DistInfo(commit_sha=_SHA, commit_date='2026-12-22T16:45:14+01:00', dirty=True)
    path = tmp_path / 'build' / 'dist_info.json'
    write_dist_info(dist_info, path)

    assert DistInfo.load(path) == dist_info


def test_clean_checkout_reports_its_commit(checkout: Path) -> None:
    # Ignored build output must not make the checkout dirty
    (checkout / 'build').mkdir()
    (checkout / 'build' / 'output').write_text('', encoding='utf-8')
    dist_info = read_git_info(checkout)

    assert dist_info is not None
    assert dist_info.commit_sha == _git(checkout, 'rev-parse', 'HEAD')
    assert dist_info.commit_date == _git(checkout, 'log', '-1', '--format=%cI')
    assert not dist_info.dirty


@pytest.mark.parametrize('filename', ['app.py', 'new.py'])
def test_changed_and_untracked_files_are_dirty(checkout: Path, filename: str) -> None:
    (checkout / filename).write_text('changed = True\n', encoding='utf-8')

    dist_info = read_git_info(checkout)

    assert dist_info is not None
    assert dist_info.dirty


def test_source_archive_inside_another_checkout_has_no_commit(checkout: Path) -> None:
    archive = checkout / 'archive'
    archive.mkdir()

    assert read_git_info(archive) is None


def test_checkout_without_commits_has_no_commit(tmp_path: Path) -> None:
    _git(tmp_path, 'init', '-q')

    assert read_git_info(tmp_path) is None


def test_missing_git_has_no_commit(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv('PATH', '')

    assert read_git_info(checkout) is None
    assert 'Could not read the Git commit' in caplog.text


def test_stuck_git_has_no_commit(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*_args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired('git', cast('float', kwargs['timeout']))

    monkeypatch.setattr(git_info.subprocess, 'run', hang)

    assert read_git_info(checkout) is None
