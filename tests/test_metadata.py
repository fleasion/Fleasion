from __future__ import annotations

import dataclasses

import pytest

from fleasion import __version__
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
    metadata = dataclasses.replace(APP_METADATA, version='2.4.2b1', dist_info=dist_info)

    assert metadata.version_label == expected
