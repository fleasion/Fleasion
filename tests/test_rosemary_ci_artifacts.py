"""Checks for GitHub Actions' Rosemary architecture artifact reuse."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parent.parent
VERIFIER = ROOT / '.github/scripts/verify_rosemary_candidate.py'
SOURCE = 'ceba90a91a010e42c392bf724cbc0b8742a074f9'
PREVIOUS_SOURCE = '4d6cd0e7bcdd2f3a43b0f97c399845f59d325b5b'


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
