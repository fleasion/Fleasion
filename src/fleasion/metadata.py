"""What the application knows about itself."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from functools import cached_property
from importlib.metadata import PackageNotFoundError, metadata as distribution_metadata
from pathlib import Path

from fleasion import __version__
from fleasion.dist_info import DistInfo
from fleasion.git_info import read_git_info

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, kw_only=True)
class AppMetadata:
    """The application's name, version, links and credits."""

    name: str

    version: str
    """Version from ``pyproject.toml``, without the commit."""

    dist_info: DistInfo
    """Commit of a packaged build."""

    from_source: bool
    """Whether this is running from source instead of a packaged build."""

    repository: str
    """URL of the source repository, or empty if the package metadata is missing."""

    discord: str
    """Discord invite, without a scheme."""

    author: str

    logic: str

    concept: str

    @cached_property
    def version_label(self) -> str:
        """The version for display, with the commit when it is known.

        From source, the commit is the one checked out when this is first read.
        """
        details: list[str] = []
        dist_info = self.dist_info
        if self.from_source:
            details.append('source')
            dist_info = read_git_info(_PROJECT_ROOT) or dist_info

        if dist_info.commit_sha:
            details.append(dist_info.short_commit_sha)
            if dist_info.dirty:
                details.append('dirty')

        return f'{self.version} ({", ".join(details)})' if details else self.version


def _project_url(label: str) -> str:
    """Read a labeled project URL from bundled distribution metadata."""
    try:
        values = distribution_metadata('fleasion').get_all('Project-URL') or []
    except PackageNotFoundError:
        return ''

    wanted_label = label.casefold()
    for value in values:
        current_label, separator, url = value.partition(',')
        if separator and current_label.strip().casefold() == wanted_label:
            return url.strip()
    return ''


APP_METADATA = AppMetadata(
    name='Fleasion',
    version=__version__,
    dist_info=DistInfo.load(),
    from_source=not getattr(sys, 'frozen', False),
    repository=_project_url('Repository'),
    discord='discord.gg/hXyhKehEZF',
    author='@8ar__, @dis_spencer, @1_v, @yeha.',
    logic='@blockce, @0100152000022000, @emk530',
    concept='@cro.p',
)
