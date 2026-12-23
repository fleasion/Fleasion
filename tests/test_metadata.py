from __future__ import annotations

from fleasion import __version__
from fleasion.metadata import APP_METADATA


def test_version_and_repository_come_from_the_project() -> None:
    assert APP_METADATA.version == __version__
    assert APP_METADATA.repository == 'https://github.com/fleasion/Fleasion'
