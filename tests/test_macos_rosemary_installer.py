"""Pinned macOS Rosemary installation remains isolated, checked and non-destructive."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tarfile
from typing import TYPE_CHECKING

import pytest

from fleasion.utils.macos.rosemary import installer

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def pin() -> installer.PinnedBuild:
    return installer.PinnedBuild(
        'a' * 40, 'b' * 40, 'fleasion-rosemary-test',
        {'arm64': '0' * 64, 'x86_64': 'f' * 64},
        {'arm64': '0' * 64, 'x86_64': 'f' * 64},
    )


def _make_archive(path: Path, pin: installer.PinnedBuild, *, malicious: bool = False) -> str:
    binary = b'arm64 test build bytes'
    vulkan = b'fake-universal-moltenvk'
    manifest = {
        'schema_version': 1,
        'platform': 'macos',
        'arch': 'arm64',
        'source_commit': pin.source_commit,
        'get_task_allow': True,
        'metal_backend': 'native',
        'upstream_base': pin.upstream_base,
        'binary_sha256': hashlib.sha256(binary).hexdigest(),
        'vulkan_library': 'MoltenVK',
        'vulkan_version': '1.4.2',
        'vulkan_library_sha256': hashlib.sha256(vulkan).hexdigest(),
    }
    files = {
        'Rosemary/bin/rosemary': binary,
        'Rosemary/lib/libMoltenVK.dylib': vulkan,
        'Rosemary/LICENSE-MoltenVK': b'MoltenVK Apache-2.0 license',
        'Rosemary/source.json': json.dumps(manifest).encode(),
        'Rosemary/LICENSE': b'license',
        'Rosemary/usage.md': b'usage',
    }
    if malicious:
        files['Rosemary/../../bad'] = b'payload'
    with tarfile.open(path, 'w:gz') as archive:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest_hash(archive: Path) -> str:
    with tarfile.open(archive, 'r:gz') as compressed:
        manifest = compressed.extractfile('Rosemary/source.json')
        assert manifest is not None
        return hashlib.sha256(manifest.read()).hexdigest()



def test_bundled_rosemary_pin_matches_published_signed_main_pointer(tmp_path: Path) -> None:
    from pathlib import Path

    from fleasion.utils.macos.rosemary.updates import verify_document

    signed = verify_document((Path(__file__).resolve().parent.parent /
                              'rosemary-updates/latest.json').read_bytes())
    assert installer.PINNED_BUILD.available
    assert installer.PINNED_BUILD.source_commit == installer.PINNED_BUILD.upstream_base
    assert installer.PINNED_BUILD.source_commit == 'ceba90a91a010e42c392bf724cbc0b8742a074f9'
    assert installer.PINNED_BUILD.release_tag == 'fleasion-rosemary-ceba90a91a01'
    assert installer.PINNED_RELEASE_GENERATION == signed.generation
    assert installer.PINNED_BUILD == signed.pin
    assert installer.installed_binary(config_dir=tmp_path) is None
    assert installer.release_url(installer.PINNED_BUILD, 'arm64').startswith(
        'https://github.com/fleasion/fleasion-rosemary/releases/download/'
    )


def test_unpublished_release_refuses_download(pin: installer.PinnedBuild, tmp_path: Path) -> None:
    unconfigured = installer.PinnedBuild('', pin.upstream_base, pin.release_tag, {})
    assert installer.installed_binary(unconfigured, config_dir=tmp_path) is None
    with pytest.raises(installer.PinnedRuntimeError, match='not been published'):
        installer.install_pinned_runtime(unconfigured, arch='arm64', config_dir=tmp_path)


def test_verified_install_and_existing_install_are_idempotent(
    pin: installer.PinnedBuild, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = tmp_path / 'release.tar.gz'
    sha = _make_archive(archive, pin)
    pinned = installer.PinnedBuild(
        pin.source_commit, pin.upstream_base, pin.release_tag,
        {'arm64': sha, 'x86_64': 'f' * 64},
        {'arm64': _manifest_hash(archive), 'x86_64': 'f' * 64},
    )
    downloads: list[str] = []

    def download(url: str, destination: Path, digest: str) -> None:
        assert url == installer.release_url(pinned, 'arm64')
        assert digest == sha
        downloads.append(url)
        destination.write_bytes(archive.read_bytes())

    monkeypatch.setattr(installer, '_download_archive', download)
    monkeypatch.setattr(installer, '_verify_signature', lambda _p: None)
    binary = installer.install_pinned_runtime(pinned, arch='arm64', config_dir=tmp_path)
    assert binary.read_bytes() == b'arm64 test build bytes'
    assert (binary.parent.parent / 'lib' / 'libMoltenVK.dylib').read_bytes() == b'fake-universal-moltenvk'
    assert binary.stat().st_mode & 0o777 == 0o700
    assert installer.installed_binary(pinned, arch='arm64', config_dir=tmp_path) == binary
    assert installer.install_pinned_runtime(pinned, arch='arm64', config_dir=tmp_path) == binary
    assert len(downloads) == 1



def test_tampered_installed_binary_and_matching_local_manifest_are_rejected(
    pin: installer.PinnedBuild, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = tmp_path / 'release.tar.gz'
    sha = _make_archive(archive, pin)
    pinned = installer.PinnedBuild(
        pin.source_commit, pin.upstream_base, pin.release_tag,
        {'arm64': sha, 'x86_64': 'f' * 64},
        {'arm64': _manifest_hash(archive), 'x86_64': 'f' * 64},
    )
    monkeypatch.setattr(installer, '_download_archive', lambda _u, dest, _h: dest.write_bytes(archive.read_bytes()))
    monkeypatch.setattr(installer, '_verify_signature', lambda _p: None)
    binary = installer.install_pinned_runtime(pinned, arch='arm64', config_dir=tmp_path)
    binary.write_bytes(b'tampered-binary')
    manifest = binary.parent.parent / 'source.json'
    data = json.loads(manifest.read_text())
    data['binary_sha256'] = hashlib.sha256(binary.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    assert installer.installed_binary(pinned, arch='arm64', config_dir=tmp_path) is None


def _serve(archive: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Download *archive* for every request, with a code signature that passes."""

    def download(_url: str, destination: Path, _digest: str) -> None:
        destination.write_bytes(archive.read_bytes())

    def accept(_path: Path) -> None:
        return None

    monkeypatch.setattr(installer, '_download_archive', download)
    monkeypatch.setattr(installer, '_verify_signature', accept)


@pytest.mark.parametrize('damage', ['changed', 'missing', 'leftover-file', 'link'])
def test_damaged_install_is_replaced_by_a_verified_download(
    pin: installer.PinnedBuild, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damage: str
) -> None:
    archive = tmp_path / 'release.tar.gz'
    sha = _make_archive(archive, pin)
    pinned = installer.PinnedBuild(
        pin.source_commit, pin.upstream_base, pin.release_tag,
        {'arm64': sha, 'x86_64': 'f' * 64},
        {'arm64': _manifest_hash(archive), 'x86_64': 'f' * 64},
    )
    _serve(archive, monkeypatch)
    binary = installer.install_pinned_runtime(pinned, arch='arm64', config_dir=tmp_path)
    root = installer.install_root(pinned, config_dir=tmp_path)
    elsewhere = tmp_path / 'elsewhere'

    match damage:
        case 'changed':
            binary.write_bytes(b'half a file')
        case 'missing':
            binary.unlink()
        case 'leftover-file':
            shutil.rmtree(root)
            root.write_bytes(b'not a folder')
        case _:
            root.rename(elsewhere)
            root.symlink_to(elsewhere)

    assert installer.install_pinned_runtime(pinned, arch='arm64', config_dir=tmp_path) == binary
    assert installer.installed_binary(pinned, arch='arm64', config_dir=tmp_path) == binary

    # Only the new install is left beside it, and a link's target is not ours to delete
    assert list(root.parent.iterdir()) == [root]
    assert damage != 'link' or (elsewhere / 'bin' / 'rosemary').is_file()


def test_damaged_install_stays_when_the_new_download_is_refused(
    pin: installer.PinnedBuild, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = tmp_path / 'release.tar.gz'
    sha = _make_archive(archive, pin)
    pinned = installer.PinnedBuild(
        pin.source_commit, pin.upstream_base, pin.release_tag,
        {'arm64': sha, 'x86_64': 'f' * 64},
        {'arm64': _manifest_hash(archive), 'x86_64': 'f' * 64},
    )
    root = installer.install_root(pinned, config_dir=tmp_path)
    root.mkdir(parents=True)
    (root / 'leftover').write_bytes(b'old')

    def refuse(_path: Path) -> None:
        msg = 'code-signature validation failed'
        raise installer.PinnedRuntimeError(msg)

    _serve(archive, monkeypatch)
    monkeypatch.setattr(installer, '_verify_signature', refuse)
    with pytest.raises(installer.PinnedRuntimeError, match='code-signature'):
        installer.install_pinned_runtime(pinned, arch='arm64', config_dir=tmp_path)

    assert (root / 'leftover').read_bytes() == b'old'


def test_tampered_archive_never_installs(
    pin: installer.PinnedBuild, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = tmp_path / 'malicious.tar.gz'
    sha = _make_archive(archive, pin, malicious=True)
    pinned = installer.PinnedBuild(
        pin.source_commit, pin.upstream_base, pin.release_tag,
        {'arm64': sha, 'x86_64': 'f' * 64},
        {'arm64': _manifest_hash(archive), 'x86_64': 'f' * 64},
    )
    monkeypatch.setattr(installer, '_download_archive', lambda _url, dest, _sha: dest.write_bytes(archive.read_bytes()))
    monkeypatch.setattr(installer, '_verify_signature', lambda _p: None)
    with pytest.raises(installer.PinnedRuntimeError, match='unexpected files'):
        installer.install_pinned_runtime(pinned, arch='arm64', config_dir=tmp_path)
    assert not installer.install_root(pinned, config_dir=tmp_path).exists()
    assert not (tmp_path / 'bad').exists()


def test_source_commit_mismatch_cannot_be_reused(
    pin: installer.PinnedBuild, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = tmp_path / 'release.tar.gz'
    _make_archive(archive, pin)
    other = installer.PinnedBuild(
        'c' * 40, pin.upstream_base, pin.release_tag,
        {'arm64': 'e' * 64, 'x86_64': 'f' * 64},
        {'arm64': _manifest_hash(archive), 'x86_64': 'f' * 64},
    )
    monkeypatch.setattr(installer, '_download_archive', lambda _url, dest, _sha: dest.write_bytes(archive.read_bytes()))
    monkeypatch.setattr(installer, '_verify_signature', lambda _p: None)
    with pytest.raises(installer.PinnedRuntimeError, match='source revision'):
        installer.install_pinned_runtime(other, arch='arm64', config_dir=tmp_path)


@pytest.mark.parametrize('known_length', [True, False])
def test_streamed_download_reports_real_bytes_without_changing_verification(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, known_length: bool
) -> None:
    data = b'Rosemary-test-download-' * 100_000
    url = 'https://github.com/fleasion/fleasion-rosemary/releases/download/test/runtime.tar.gz'

    class FakeResponse(io.BytesIO):
        def __init__(self) -> None:
            super().__init__(data)
            self.headers = {'Content-Length': str(len(data))} if known_length else {}

        def geturl(self) -> str:
            return url

    monkeypatch.setattr(
        installer.urllib.request, 'urlopen', lambda _request, timeout: FakeResponse()
    )
    events: list[tuple[int, int | None]] = []
    destination = tmp_path / 'runtime.tar.gz'
    installer._download_archive(
        url, destination, hashlib.sha256(data).hexdigest(), progress=lambda n, total: events.append((n, total))
    )
    assert destination.read_bytes() == data
    assert events[0] == (0, len(data) if known_length else None)
    assert events[-1] == (len(data), len(data))
    assert any(0 < received < len(data) for received, _total in events)
    assert all(events[i][0] <= events[i + 1][0] for i in range(len(events) - 1))


def test_streamed_download_cannot_claim_verified_success_on_hash_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url = 'https://github.com/fleasion/fleasion-rosemary/releases/download/test/runtime.tar.gz'

    class FakeResponse(io.BytesIO):
        headers = {'Content-Length': '10'}

        def geturl(self) -> str:
            return url

    monkeypatch.setattr(
        installer.urllib.request, 'urlopen',
        lambda _request, timeout: FakeResponse(b'1234567890'),
    )
    events: list[tuple[int, int | None]] = []
    with pytest.raises(installer.PinnedRuntimeError, match='checksum'):
        installer._download_archive(
            url, tmp_path / 'runtime.tar.gz', '0' * 64,
            progress=lambda n, total: events.append((n, total)),
        )
    assert events[0] == (0, 10)
    assert events[-1] == (10, 10)


def test_download_rejects_non_https_github_urls(tmp_path: Path) -> None:
    for url in ('file:///private/test', 'http://github.com/something', 'https://evil.example/archive'):
        with pytest.raises(installer.PinnedRuntimeError, match='GitHub HTTPS'):
            installer._download_archive(url, tmp_path / 'archive.tar.gz', '0' * 64)
