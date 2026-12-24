"""Read the checked out Git commit, to record it in a build or show it when running from source."""

from __future__ import annotations

import logging
import subprocess
from typing import TYPE_CHECKING

import orjson

from fleasion.dist_info import DistInfo

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 5
"""How long Git may take, since the app waits for it when it starts from source."""


def _git(project_root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ['git', '--no-optional-locks', *arguments],  # ruff: ignore[start-process-with-partial-path] - Git is found through PATH
        cwd=project_root,
        check=True,
        capture_output=True,
        encoding='utf-8',
        timeout=_TIMEOUT_SECONDS,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    return result.stdout.strip()


def read_git_info(project_root: Path) -> DistInfo | None:
    """Describe the checked out commit, or return None if Git cannot tell."""
    # A source archive unpacked inside another repository must not report that one's commit
    if not (project_root / '.git').exists():
        return None

    # Untracked files count as dirty too, since the spec bundles every module it finds
    try:
        commit_sha, commit_date = _git(project_root, 'log', '-1', '--format=%H%n%cI').splitlines()
        dirty = bool(_git(project_root, 'status', '--porcelain', '--untracked-files=normal'))
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning(f'Could not read the Git commit: {exc}')
        return None

    return DistInfo(commit_sha=commit_sha, commit_date=commit_date, dirty=dirty)


def write_dist_info(dist_info: DistInfo, path: Path) -> None:
    """Write build information to a file that ``DistInfo.load`` can read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(orjson.dumps(dist_info._asdict()))
