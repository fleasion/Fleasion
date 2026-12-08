"""Checks for GitHub Actions' Rosemary architecture artifact reuse."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parent.parent
VERIFIER = ROOT / '.github/scripts/verify_rosemary_candidate.py'
WORKFLOW = ROOT / '.github/workflows/rosemary-upstream-macos.yml'
SOURCE = '4d6cd0e7bcdd2f3a43b0f97c399845f59d325b5b'
PREVIOUS_SOURCE = '844e35720c769129268b63b0708476c7fa641d0e'


def test_candidate_workflow_targets_expected_upstream_revision() -> None:
    assert f'ROSEMARY_SOURCE_COMMIT: {SOURCE}\n' in WORKFLOW.read_text()


def _plan_script() -> str:
    """Extract the literal Bash script without requiring a YAML test dependency."""
    text = WORKFLOW.read_text()
    section = text.split('      - name: Validate inputs and plan each architecture\n', 1)[1]
    block = section.split('        run: |\n', 1)[1].split('\n  rosemary:\n', 1)[0]
    return textwrap.dedent(block)


FILES = {
    'Rosemary/bin/rosemary': b'fixture-executable',
    'Rosemary/lib/libMoltenVK.dylib': b'fixture-moltenvk',
    'Rosemary/LICENSE': b'license',
    'Rosemary/LICENSE-MoltenVK': b'vulkan-license',
    'Rosemary/usage.md': b'usage',
}


def _candidate(
    target: Path,
    *,
    arch: str = 'arm64',
    source: str = SOURCE,
    extras: Mapping[str, bytes] | None = None,
    duplicate: bool = False,
    link: bool = False,
) -> tuple[Path, Path, Path]:
    target.mkdir(parents=True, exist_ok=True)
    name = f'Rosemary-Fleasion-{SOURCE[:12]}-macos-{arch}'
    archive = target / f'{name}.tar.gz'
    manifest_file = target / f'{name}.json'
    sums = target / f'SHA256SUMS.{arch}'
    manifest = {
        'schema_version': 1,
        'platform': 'macos',
        'arch': arch,
        'source_commit': source,
        'upstream_base': source,
        'get_task_allow': True,
        'metal_backend': 'native',
        'vulkan_library': 'MoltenVK',
        'vulkan_version': '1.4.2',
        'binary_sha256': hashlib.sha256(FILES['Rosemary/bin/rosemary']).hexdigest(),
        'vulkan_library_sha256': hashlib.sha256(FILES['Rosemary/lib/libMoltenVK.dylib']).hexdigest(),
    }
    data = (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode()
    manifest_file.write_bytes(data)
    entries = {**FILES, 'Rosemary/source.json': data, **(extras or {})}
    with tarfile.open(archive, 'w:gz') as zipped:
        for filename, payload in entries.items():
            member = tarfile.TarInfo(filename)
            member.size = len(payload)
            zipped.addfile(member, io.BytesIO(payload))
        if duplicate:
            member = tarfile.TarInfo('Rosemary/bin/rosemary')
            member.size = len(FILES['Rosemary/bin/rosemary'])
            zipped.addfile(member, io.BytesIO(FILES['Rosemary/bin/rosemary']))
        if link:
            member = tarfile.TarInfo('Rosemary/external')
            member.type = tarfile.SYMTYPE
            member.linkname = '/etc/passwd'
            zipped.addfile(member)
    _write_sums(archive, manifest_file, sums)
    return archive, manifest_file, sums


def _write_sums(archive: Path, manifest_file: Path, sums: Path) -> None:
    sums.write_text(''.join(
        f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n'
        for path in (archive, manifest_file)
    ), encoding='utf-8')


def _verify(path: Path, arch: str = 'arm64') -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(VERIFIER), '--directory', str(path),
         '--arch', arch, '--source-commit', SOURCE],
        text=True, capture_output=True, check=False,
    )


def test_candidate_verifier_accepts_valid_architecture_artifacts(tmp_path: Path) -> None:
    for arch in ('arm64', 'x86_64'):
        folder = tmp_path / arch
        _candidate(folder, arch=arch)
        result = _verify(folder, arch)
        assert result.returncode == 0, result.stderr
        assert SOURCE in result.stdout


@pytest.mark.parametrize('failure', [
    'checksum', 'embedded_manifest', 'wrong_source', 'extra_member',
    'duplicate_member', 'symlink_member', 'extra_artifact', 'wrong_arch',
])
def test_candidate_verifier_rejects_invalid_reused_artifacts(
    tmp_path: Path, failure: str
) -> None:
    archive, manifest, sums = _candidate(
        tmp_path,
        source=PREVIOUS_SOURCE if failure == 'wrong_source' else SOURCE,
        extras={'Rosemary/undesired': b'bad'} if failure == 'extra_member' else None,
        duplicate=failure == 'duplicate_member',
        link=failure == 'symlink_member',
    )
    if failure == 'checksum':
        archive.write_bytes(archive.read_bytes() + b'changed')
    elif failure == 'embedded_manifest':
        obj = json.loads(manifest.read_text())
        obj['package'] = 'unexpected reissued manifest'
        manifest.write_text(json.dumps(obj))
        _write_sums(archive, manifest, sums)
    elif failure == 'extra_artifact':
        (tmp_path / 'unrequested-file').write_bytes(b'not expected')
    result = _verify(tmp_path, arch='x86_64' if failure == 'wrong_arch' else 'arm64')
    assert result.returncode != 0, result.stdout


@pytest.mark.parametrize('arm64, intel, builds, reuses', [
    ('', '', ['arm64', 'x86_64'], []),
    ('47413908832', '', ['x86_64'], ['arm64']),
    ('', '47417225294', ['arm64'], ['x86_64']),
    ('47413908832', '47417225294', [], ['arm64', 'x86_64']),
])
def test_workflow_plans_only_missing_architectures(
    tmp_path: Path, arm64: str, intel: str, builds: list[str], reuses: list[str]
) -> None:
    script = _plan_script()
    output = tmp_path / 'GITHUB_OUTPUT'
    environment = {
        **os.environ,
        'GITHUB_RUN_ID': '88888888',
        'GITHUB_OUTPUT': str(output),
        'REUSE_ARM64': arm64,
        'REUSE_X86_64': intel,
    }
    result = subprocess.run(['bash', '-c', script], env=environment, text=True,
                            capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    values = dict(line.split('=', 1) for line in output.read_text().splitlines())
    build_matrix = json.loads(values['build_matrix'])
    reuse_matrix = json.loads(values['reuse_matrix'])
    assert [item['arch'] for item in build_matrix['include']] == builds
    assert [item['arch'] for item in reuse_matrix['include']] == reuses
    assert int(values['build_count']) == len(builds)
    assert int(values['reuse_count']) == len(reuses)


@pytest.mark.parametrize('arm64, intel', [
    ('invalid', ''), ('-17', ''), ('88888888', ''), ('', '1; echo bad'),
])
def test_workflow_rejects_invalid_reuse_source_ids(
    tmp_path: Path, arm64: str, intel: str
) -> None:
    script = _plan_script()
    environment = {
        **os.environ,
        'GITHUB_RUN_ID': '88888888',
        'GITHUB_OUTPUT': str(tmp_path / 'outputs'),
        'REUSE_ARM64': arm64,
        'REUSE_X86_64': intel,
    }
    result = subprocess.run(['bash', '-c', script], env=environment,
                            text=True, capture_output=True, check=False)
    assert result.returncode != 0


def test_workflow_bounds_dependency_fetch_and_builds_offline() -> None:
    workflow = WORKFLOW.read_text()
    fetch = workflow.split('      - name: Fetch locked Cargo dependencies\n', 1)[1].split('\n      # Save', 1)[0]
    build = workflow.split('      - name: Build unmodified upstream Rosemary\n', 1)[1].split('\n      - name:', 1)[0]
    assert 'timeout-minutes: 10' in fetch
    assert "CARGO_NET_GIT_FETCH_WITH_CLI: 'true'" in fetch
    assert 'fetch --locked' in fetch
    assert 'build --locked --offline --release' in build
    assert workflow.index('actions/cache/restore@') < workflow.index('fetch --locked')
    assert workflow.index('fetch --locked') < workflow.index('actions/cache/save@') < workflow.index('build --locked --offline')
    assert "hashFiles('upstream/Cargo.lock')" in workflow
    assert '~/.cargo/git/db' in workflow
    assert '~/.cargo/registry/cache' in workflow
