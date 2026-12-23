"""Git information recorded in packaged builds."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import orjson

if TYPE_CHECKING:
    from typing import Self

DIST_INFO_FILENAME = 'dist_info.json'
_BUNDLED_PATH = Path(__file__).with_name(DIST_INFO_FILENAME)
_SHORT_SHA_LENGTH = 7


class DistInfo(NamedTuple):
    """The commit a packaged build was made from, or empty when running from source."""

    commit_sha: str = ''
    """Full SHA of the commit."""

    commit_date: str = ''
    """Commit date in ISO 8601 format."""

    dirty: bool = False
    """Whether the build included changes that were not committed."""

    @property
    def short_commit_sha(self) -> str:
        """The abbreviated SHA of the commit."""
        return self.commit_sha[:_SHORT_SHA_LENGTH]

    @classmethod
    def load(cls, path: Path = _BUNDLED_PATH) -> Self:
        """Read the bundled information, or return an empty one if there is none."""
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            return cls()

        return cls(**orjson.loads(content))
