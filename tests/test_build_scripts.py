"""Release builds check the package they just made, and never replace a published release."""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fleasion.scripts import macos_build
from fleasion.scripts.ci.payload import archive, linux, windows
from fleasion.version import build_artifact_version, read_project_version

# pyright: reportPrivateUsage=false

ROOT = Path(__file__).resolve().parents[1]


#
# Payload checks
#


@pytest.mark.parametrize('platform', ['Linux', 'Windows'])
def test_payload_check_reads_the_package_of_this_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str
) -> None:
    monkeypatch.chdir(ROOT)
    suffix = '.exe' if platform == 'Windows' else ''
    version = build_artifact_version(read_project_version())
    current = tmp_path / f'Fleasion-v{version}-{platform}{suffix}'
    helper = tmp_path / 'fleasion-linux-proxy-helper'
    for path in (
        tmp_path / f'Fleasion-v0.0.1-{platform}{suffix}',
        current,
        tmp_path / f'Fleasion-v99.0.0-{platform}{suffix}',
        helper,
    ):
        path.touch()

    checked: list[Path] = []

    def read_archive(executable: Path) -> archive.Archive:
        checked.append(executable)
        return archive.Archive(frozenset(), frozenset())

    module = linux if platform == 'Linux' else windows
    monkeypatch.setattr(module, 'read_archive', read_archive)
    module.verify(tmp_path)
    assert [path for path in checked if path != helper] == [current]

    # An older package must not stand in for a missing one
    current.unlink()
    assert any('Could not find' in error for error in module.verify(tmp_path))


def test_payload_check_refuses_a_build_that_cannot_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(ROOT)
    version = build_artifact_version(read_project_version())
    (tmp_path / f'Fleasion-v{version}-Linux').touch()
    (tmp_path / f'Fleasion-v{version}-Windows.exe').touch()
    (tmp_path / 'fleasion-linux-proxy-helper').touch()

    empty = archive.Archive(files=frozenset(), modules=frozenset())
    for check in (linux, windows):
        monkeypatch.setattr(check, 'read_archive', Mock(return_value=empty))
        errors = '\n'.join(check.verify(tmp_path))

        for module in ('fleasion.app.core', 'numpy', 'orjson', 'regex'):
            assert f'missing required runtime module: {module}' in errors
        assert 'missing the compiled regex module' in errors


#
# Intel copy of uv
#


class _IntelUv:
    """Answers the builder's commands and downloads for one published uv version."""

    published = '0.14.0'

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
        self.downloads: list[str] = []
        self.archive = self._pack(f'uv {self.published}')
        self.digest = hashlib.sha256(self.archive).hexdigest()
        monkeypatch.chdir(folder)
        monkeypatch.setattr(macos_build, 'subprocess_run', self._run)
        monkeypatch.setattr(macos_build.urllib.request, 'urlopen', self._open)
        monkeypatch.setattr(macos_build, 'read_project_version', lambda: '1.0.0')
        self.path = folder / '.tools/uv-x86_64-apple-darwin/uv'

    @staticmethod
    def _pack(content: str) -> bytes:
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as packed:
            member = tarfile.TarInfo('uv-x86_64-apple-darwin/uv')
            member.size = len(content)
            member.mode = 0o755
            packed.addfile(member, io.BytesIO(content.encode()))
        return stream.getvalue()

    def cache(self, content: str) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(content, encoding='utf-8')
        self.path.chmod(0o755)

    def _run(self, command: list[str], **_kwargs: object) -> SimpleNamespace:
        # The fake executable's content is what it would print
        if command[-1] != '--version':
            return SimpleNamespace(returncode=0, stdout='')
        if command[0] == 'uv':
            return SimpleNamespace(returncode=0, stdout=f'uv {self.published} (abc 2026-12-01)\n')
        program = Path(command[-2])
        output = program.read_text(encoding='utf-8') if program.is_file() else ''
        return SimpleNamespace(returncode=0 if output else 1, stdout=output)

    def _open(self, url: str, **_kwargs: object) -> io.BytesIO:
        self.downloads.append(url)
        assert f'/{self.published}/uv-x86_64-apple-darwin.tar.gz' in url
        if url.endswith('.sha256'):
            return io.BytesIO(f'{self.digest}  uv-x86_64-apple-darwin.tar.gz\n'.encode())
        return io.BytesIO(self.archive)


@pytest.fixture
def intel_uv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _IntelUv:
    return _IntelUv(monkeypatch, tmp_path)


@pytest.mark.parametrize('cached', ['uv 0.9.1 (old 2025-10-01)', '', None])
def test_intel_uv_always_matches_the_uv_running_the_build(
    intel_uv: _IntelUv, cached: str | None
) -> None:
    if cached is not None:
        intel_uv.cache(cached)

    macos_build.MacOSBuilder()._ensure_x86_uv()

    assert intel_uv.path.read_text(encoding='utf-8') == 'uv 0.14.0'


def test_matching_intel_uv_is_not_downloaded_again(intel_uv: _IntelUv) -> None:
    intel_uv.cache('uv 0.14.0 (abc 2026-12-01)')

    macos_build.MacOSBuilder()._ensure_x86_uv()

    assert intel_uv.downloads == []


def test_intel_uv_with_the_wrong_checksum_is_refused(intel_uv: _IntelUv) -> None:
    intel_uv.digest = '0' * 64

    with pytest.raises(RuntimeError, match='checksum'):
        macos_build.MacOSBuilder()._ensure_x86_uv()

    assert not intel_uv.path.exists()


#
# Draft release workflow
#


def _release_guard() -> str:
    """The shell script of the step that looks for a published release."""
    workflow = (ROOT / '.github/workflows/draft-release.yml').read_text(encoding='utf-8')
    guard, _, rest = workflow.partition('- name: Create draft GitHub release')
    assert rest, 'The step that creates the release was renamed'
    match = re.search(r'- name: Refuse to change a published release\n.*?run: \|\n(.*)', guard, re.S)
    assert match is not None, 'Nothing checks for a published release first'
    lines = match.group(1).splitlines()
    end = next(
        (index for index, line in enumerate(lines) if line.strip() and not line.startswith(' ' * 10)),
        len(lines),
    )
    return textwrap.dedent('\n'.join(lines[:end]))


@pytest.mark.skipif(sys.platform == 'win32', reason='The step runs on Linux')
@pytest.mark.parametrize(
    'output, status, allowed',
    [
        ('{"tag_name": "v1.2.3", "draft": false}', 0, False),
        ('{"message": "Not Found"}\ngh: Not Found (HTTP 404)', 1, True),
        ('gh: Service Unavailable (HTTP 503)', 1, False),
    ],
    ids=['published', 'not-published', 'unknown'],
)
def test_draft_release_run_never_changes_a_published_release(
    tmp_path: Path, output: str, status: int, allowed: bool
) -> None:
    gh = tmp_path / 'gh'
    gh.write_text(
        f'#!/bin/sh\necho "$@" > "{tmp_path}/arguments"\ncat >&2 <<EOF\n{output}\nEOF\nexit {status}\n',
        encoding='utf-8',
    )
    gh.chmod(0o755)

    result = subprocess.run(
        ['bash', '-e', '-c', _release_guard()],
        env=os.environ
        | {
            'PATH': f'{tmp_path}:{os.environ["PATH"]}',
            'GITHUB_REPOSITORY': 'owner/project',
            'RELEASE_TAG': 'v1.2.3',
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert (result.returncode == 0) is allowed, result.stdout + result.stderr
    arguments = (tmp_path / 'arguments').read_text(encoding='utf-8')
    assert 'repos/owner/project/releases/tags/v1.2.3' in arguments
