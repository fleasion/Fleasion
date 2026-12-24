from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from fleasion import __version__, metadata as metadata_module
from fleasion.dist_info import DistInfo
from fleasion.metadata import APP_METADATA

_SHA = '22b2834c0123456789abcdef0123456789abcdef'


def test_version_and_repository_come_from_the_project() -> None:
    assert APP_METADATA.version == __version__
    assert APP_METADATA.repository == 'https://github.com/fleasion/Fleasion'


@pytest.mark.parametrize(
    'dist_info,expected',
    [
        (DistInfo(), '2.4.2b1'),
        (DistInfo(commit_sha=_SHA), '2.4.2b1 (22b2834)'),
        (DistInfo(commit_sha=_SHA, dirty=True), '2.4.2b1 (22b2834, dirty)'),
    ],
)
def test_version_label(dist_info: DistInfo, expected: str) -> None:
    metadata = dataclasses.replace(
        APP_METADATA, version='2.4.2b1', dist_info=dist_info, from_source=False
    )

    assert metadata.version_label == expected


@pytest.mark.parametrize(
    'checked_out,expected',
    [
        (None, '2.4.2b1 (source)'),
        (DistInfo(commit_sha=_SHA), '2.4.2b1 (source, 22b2834)'),
        (DistInfo(commit_sha=_SHA, dirty=True), '2.4.2b1 (source, 22b2834, dirty)'),
    ],
)
def test_version_label_from_source(
    monkeypatch: pytest.MonkeyPatch, checked_out: DistInfo | None, expected: str
) -> None:
    roots: list[Path] = []

    def read(root: Path) -> DistInfo | None:
        roots.append(root)
        return checked_out

    monkeypatch.setattr(metadata_module, 'read_git_info', read)
    metadata = dataclasses.replace(APP_METADATA, version='2.4.2b1', from_source=True)

    assert metadata.version_label == expected
    assert (roots[0] / 'pyproject.toml').is_file()


def test_tests_run_from_source() -> None:
    assert APP_METADATA.from_source
