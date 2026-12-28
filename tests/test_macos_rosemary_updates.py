"""Authenticated, deferred and user-consented Rosemary runtime updates."""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from fleasion.utils.macos.rosemary import installer
from fleasion.utils.macos.rosemary import updates

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def signing_key(monkeypatch: pytest.MonkeyPatch) -> Ed25519PrivateKey:
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    monkeypatch.setattr(updates, '_UPDATE_PUBLIC_KEY_B64', base64.b64encode(raw).decode())
    return key


def _signed(
    key: Ed25519PrivateKey, *, generation: int = 1300, sha: str = 'b' * 40,
    changes: dict[str, object] | None = None,
) -> bytes:
    payload: dict[str, object] = {
        'generation': generation,
        'source_commit': sha,
        'upstream_base': sha,
        'release_tag': f'fleasion-rosemary-{sha[:12]}',
        'archive_sha256': {'arm64': 'a' * 64, 'x86_64': 'b' * 64},
        'manifest_sha256': {'arm64': 'c' * 64, 'x86_64': 'd' * 64},
    }
    payload.update(changes or {})
    signature = key.sign(updates._canonical(payload))
    return json.dumps({
        'schema': 1,
        'payload': payload,
        'signature': base64.b64encode(signature).decode(),
    }).encode()


def test_authenticated_document_accepts_expected_both_arches(
    signing_key: Ed25519PrivateKey,
) -> None:
    signed = _signed(signing_key)
    validated = updates.verify_document(signed)
    assert validated.generation == 1300
    assert validated.pin.source_commit == 'b' * 40
    assert validated.pin.release_tag == 'fleasion-rosemary-' + 'b' * 12
    assert validated.pin.available
    assert validated.signed_document == signed


@pytest.mark.parametrize('changed', [
    {'release_tag': 'other-repo'},
    {'source_commit': 'd' * 40},
    {'archive_sha256': {'arm64': 'a' * 64}},
    {'manifest_sha256': {'arm64': 'z' * 64, 'x86_64': 'd' * 64}},
    {'generation': True},
    {'generation': -4},
    {'generation': 0},
])
def test_signed_but_invalid_payload_rejected(
    signing_key: Ed25519PrivateKey, changed: dict[str, object]
) -> None:
    with pytest.raises(updates.RosemaryUpdateError):
        updates.verify_document(_signed(signing_key, changes=changed))


def test_tampered_signature_and_oversize_rejected(signing_key: Ed25519PrivateKey) -> None:
    signed = _signed(signing_key)
    changed = json.loads(signed)
    changed['payload']['archive_sha256']['arm64'] = 'e' * 64
    with pytest.raises(updates.RosemaryUpdateError, match='signature'):
        updates.verify_document(json.dumps(changed).encode())
    with pytest.raises(updates.RosemaryUpdateError):
        updates.verify_document(b'x' * 20000)
    with pytest.raises(updates.RosemaryUpdateError):
        updates.verify_document(b'{}')


def test_signed_update_is_only_installed_after_explicit_selection(
    signing_key: Ed25519PrivateKey, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Simulate an older Fleasion app; real bundled default pins a newer run ID
    monkeypatch.setattr(installer, 'PINNED_RELEASE_GENERATION', 0)
    latest = updates.verify_document(_signed(signing_key))
    target = installer.install_root(latest.pin, config_dir=tmp_path) / 'bin/rosemary'
    installed: set[str] = set()
    monkeypatch.setattr(
        installer, 'installed_binary',
        lambda pin=installer.PINNED_BUILD, *, config_dir=None, arch=None:
            target if pin.source_commit in installed else None,
    )
    assert updates.selected_update(config_dir=tmp_path) is None
    assert updates.available_update(latest, config_dir=tmp_path)
    assert updates.selected_build(config_dir=tmp_path) == installer.PINNED_BUILD
    with pytest.raises(updates.RosemaryUpdateError, match='not installed'):
        updates.select_installed_update(latest, config_dir=tmp_path)
    assert not updates._selection_path(tmp_path).exists()

    installed.add(latest.pin.source_commit)
    updates.select_installed_update(latest, config_dir=tmp_path)
    assert updates.selected_update(config_dir=tmp_path) == latest
    assert updates.selected_build(config_dir=tmp_path) == latest.pin
    assert not updates.available_update(latest, config_dir=tmp_path)
    assert (updates._selection_path(tmp_path).stat().st_mode & 0o777) == 0o600

    older = updates.verify_document(_signed(signing_key, generation=1299, sha='c' * 40))
    assert not updates.available_update(older, config_dir=tmp_path)
    installed.add(older.pin.source_commit)
    with pytest.raises(updates.RosemaryUpdateError, match='rollback'):
        updates.select_installed_update(older, config_dir=tmp_path)
    assert updates.selected_update(config_dir=tmp_path) == latest


def test_untrusted_selection_cannot_override_bundled_pin(
    signing_key: Ed25519PrivateKey, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    signed = _signed(signing_key)
    path = updates._selection_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(signed)
    monkeypatch.setattr(installer, 'installed_binary', lambda *_a, **_kw: None)
    assert updates.selected_build(config_dir=tmp_path) == installer.PINNED_BUILD
    path.write_bytes(signed + b'corruption')
    assert updates.selected_update(config_dir=tmp_path) is None
    assert updates.selected_build(config_dir=tmp_path) == installer.PINNED_BUILD
    path.unlink()
    path.symlink_to(tmp_path / 'elsewhere')
    assert updates.selected_update(config_dir=tmp_path) is None


def test_fetch_accepts_only_https_raw_github_signed_response(
    signing_key: Ed25519PrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _signed(signing_key)

    class FakeResponse:
        def __init__(self, target: str) -> None:
            self.target = target

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def geturl(self) -> str:
            return self.target

        def read(self, count: int) -> bytes:
            assert count == updates._MAX_UPDATE_BYTES + 1
            return payload

    monkeypatch.setattr(
        updates.urllib.request, 'urlopen',
        lambda _request, *, timeout: FakeResponse(updates._UPDATE_URL),
    )
    assert updates.fetch_latest().generation == 1300
    monkeypatch.setattr(
        updates.urllib.request, 'urlopen',
        lambda _request, *, timeout: FakeResponse('https://attacker.example/index.json'),
    )
    with pytest.raises(updates.RosemaryUpdateError, match='redirected'):
        updates.fetch_latest()


def test_deleted_selected_runtime_is_reoffered_without_allowing_rollback(
    signing_key: Ed25519PrivateKey, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A missing runtime remains eligible for reinstall at its signed generation."""
    latest = updates.verify_document(_signed(signing_key, generation=installer.PINNED_RELEASE_GENERATION + 1))
    binary = tmp_path / 'signed-rosemary'
    binary.write_bytes(b'verified-install-placeholder')

    def installed(
        pin: installer.PinnedBuild = installer.PINNED_BUILD,
        *,
        config_dir: Path | None = None,
        arch: str | None = None,
    ) -> Path | None:
        return binary if binary.exists() and pin == latest.pin else None

    monkeypatch.setattr(installer, 'installed_binary', installed)
    updates.select_installed_update(latest, config_dir=tmp_path)
    assert not updates.available_update(latest, config_dir=tmp_path)
    binary.unlink()
    assert updates.selected_build(config_dir=tmp_path) == installer.PINNED_BUILD
    assert updates.available_update(latest, config_dir=tmp_path)
    old = updates.verify_document(_signed(signing_key, generation=installer.PINNED_RELEASE_GENERATION, sha='c' * 40))
    assert not updates.available_update(old, config_dir=tmp_path)


def test_updated_fleasion_bundle_cannot_be_downgraded_by_old_signed_selection(
    signing_key: Ed25519PrivateKey, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    old = updates.verify_document(_signed(signing_key, generation=1300))
    monkeypatch.setattr(installer, 'PINNED_RELEASE_GENERATION', 2000)
    monkeypatch.setattr(installer, 'installed_binary', lambda *_a, **_kw: tmp_path / 'rosemary')
    assert not updates.available_update(old, config_dir=tmp_path)
    with pytest.raises(updates.RosemaryUpdateError, match='downgrade'):
        updates.select_installed_update(old, config_dir=tmp_path)
    assert updates.selected_build(config_dir=tmp_path) == installer.PINNED_BUILD

    new = updates.verify_document(_signed(signing_key, generation=2100, sha='c' * 40))
    assert updates.available_update(new, config_dir=tmp_path)


def test_rebuilt_runtime_of_the_same_commit_is_offered(
    signing_key: Ed25519PrivateKey, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def installed(*_args: object, **_kwargs: object) -> Path:
        return tmp_path / 'rosemary'

    monkeypatch.setattr(installer, 'PINNED_RELEASE_GENERATION', 0)
    monkeypatch.setattr(installer, 'installed_binary', installed)
    current = updates.verify_document(_signed(signing_key, generation=1300))
    updates.select_installed_update(current, config_dir=tmp_path)

    # Publishing the same files again only raises the generation
    republished = updates.verify_document(_signed(signing_key, generation=1301))
    assert not updates.available_update(republished, config_dir=tmp_path)

    rebuilt = updates.verify_document(
        _signed(
            signing_key,
            generation=1302,
            changes={
                'archive_sha256': {'arm64': 'e' * 64, 'x86_64': 'f' * 64},
                'manifest_sha256': {'arm64': '1' * 64, 'x86_64': '2' * 64},
            },
        )
    )
    assert updates.available_update(rebuilt, config_dir=tmp_path)
