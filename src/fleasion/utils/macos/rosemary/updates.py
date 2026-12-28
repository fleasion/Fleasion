"""Authenticated, optional Rosemary runtime updates for experimental macOS support."""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import tempfile
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn, cast
from urllib.parse import urlsplit
lazy from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from fleasion.utils.paths import CONFIG_DIR

from . import installer

if TYPE_CHECKING:
    from collections.abc import Mapping

# Ed25519 trust anchor. The private signing key is kept outside the repository
# and must be configured as ROSEMARY_UPDATE_SIGNING_KEY_B64 in GitHub Actions.
_UPDATE_PUBLIC_KEY_B64 = 'X/lHYvw9CU592PlLLt2rmKpl0HVBMxLivctpc5eBHTo='
_UPDATE_URL = (
    'https://raw.githubusercontent.com/fleasion/Fleasion/main/rosemary-updates/latest.json'
)
_SELECTION_FILE = 'selected-update.json'
_MAX_UPDATE_BYTES = 16 * 1024
_COMMIT = re.compile(r'[0-9a-f]{40}\Z')
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')
_ARCHES = {'arm64', 'x86_64'}


class RosemaryUpdateError(ValueError):
    """The remote Rosemary update metadata is not trusted or usable."""


def _reject(message: str) -> NoReturn:
    raise RosemaryUpdateError(message)


@dataclass(frozen=True, slots=True)
class VerifiedUpdate:
    generation: int
    pin: installer.PinnedBuild
    signed_document: bytes


def _canonical(payload: Mapping[str, object]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def verify_document(data: bytes, *, public_key: bytes | None = None) -> VerifiedUpdate:
    """Accept only a signed, schema-checked immutable release descriptor."""
    if not data or len(data) > _MAX_UPDATE_BYTES:
        _reject('Rosemary update descriptor exceeds its size limit')
    try:  # ruff: ignore[too-many-statements-in-try-clause]
        document: object = json.loads(data)
        if not isinstance(document, dict):
            _reject('Invalid Rosemary update envelope')
        envelope = cast('dict[str, object]', document)
        if set(envelope) != {'schema', 'payload', 'signature'}:
            _reject('Invalid Rosemary update envelope')
        if type(envelope['schema']) is not int or envelope['schema'] != 1:
            _reject('Unsupported Rosemary update envelope')
        payload = envelope['payload']
        if not isinstance(payload, dict):
            _reject('Invalid Rosemary update payload')
        props = cast('dict[str, object]', payload)
        if set(props) != {
            'generation',
            'source_commit',
            'upstream_base',
            'release_tag',
            'archive_sha256',
            'manifest_sha256',
        }:
            _reject('Unexpected Rosemary update payload fields')
        signature = envelope['signature']
        if not isinstance(signature, str):
            _reject('Rosemary update signature is missing')
        key = public_key or base64.b64decode(_UPDATE_PUBLIC_KEY_B64, validate=True)
        Ed25519PublicKey.from_public_bytes(key).verify(
            base64.b64decode(signature, validate=True), _canonical(props)
        )
        generation = props['generation']
        source = props['source_commit']
        upstream = props['upstream_base']
        tag = props['release_tag']
        archives = props['archive_sha256']
        manifests = props['manifest_sha256']
        if type(generation) is not int or not 0 < generation < 2**63:
            _reject('Invalid Rosemary update generation')
        if (
            not isinstance(source, str)
            or not _COMMIT.fullmatch(source)
            or upstream != source
            or not isinstance(tag, str)
            or tag != f'fleasion-rosemary-{source[:12]}'
        ):
            _reject('Invalid Rosemary update source identity')
        for digests in (archives, manifests):
            if not isinstance(digests, dict):
                _reject('Invalid Rosemary update checksums')
            hashes = cast('dict[object, object]', digests)
            if set(hashes) != _ARCHES or any(
                not isinstance(value, str) or not _DIGEST.fullmatch(value)
                for value in hashes.values()
            ):
                _reject('Invalid Rosemary update checksums')
        pin = installer.PinnedBuild(
            source, source, tag, cast('dict[str, str]', archives), cast('dict[str, str]', manifests)
        )
        if not pin.available:
            _reject('Rosemary update cannot be installed')
        return VerifiedUpdate(generation, pin, data)
    except (
        ValueError,
        UnicodeDecodeError,
        TypeError,
        KeyError,
        InvalidSignature,
        binascii.Error,
    ) as exc:
        if isinstance(exc, RosemaryUpdateError):
            raise
        msg = 'Invalid or untrusted Rosemary update signature/metadata'
        raise RosemaryUpdateError(msg) from exc


def fetch_latest() -> VerifiedUpdate:
    """Fetch the signed update pointer without blocking the GUI thread."""
    request = urllib.request.Request(
        _UPDATE_URL, headers={'User-Agent': 'Fleasion-macOS-Rosemary-Updates'}
    )
    with urllib.request.urlopen(request, timeout=8) as response:  # ruff: ignore[suspicious-url-open-usage] - Fixed URL, signed payload
        location = urlsplit(str(response.geturl()))
        if location.scheme != 'https' or location.hostname != 'raw.githubusercontent.com':
            _reject('Rosemary update source redirected unexpectedly')
        data = response.read(_MAX_UPDATE_BYTES + 1)
    return verify_document(data)


def _selection_path(config_dir: Path | None = None) -> Path:
    root = config_dir if config_dir is not None else CONFIG_DIR
    return root / 'runtimes' / 'rosemary' / _SELECTION_FILE


def selected_update(*, config_dir: Path | None = None) -> VerifiedUpdate | None:
    """Read and reverify the user's previously consented update selection."""
    path = _selection_path(config_dir)
    try:
        if path.is_symlink() or path.stat().st_size > _MAX_UPDATE_BYTES:
            return None
        return verify_document(path.read_bytes())
    except OSError, RosemaryUpdateError:
        return None


def selected_build(*, config_dir: Path | None = None) -> installer.PinnedBuild:
    """Use an installed, signature-verified user selection or the bundled pin."""
    selected = selected_update(config_dir=config_dir)
    if (
        selected is not None
        and selected.generation > installer.PINNED_RELEASE_GENERATION
        and installer.installed_binary(selected.pin, config_dir=config_dir)
    ):
        return selected.pin
    return installer.PINNED_BUILD


def available_update(latest: VerifiedUpdate, *, config_dir: Path | None = None) -> bool:
    """Check if a newly signed revision supersedes the selected runtime."""
    selected = selected_update(config_dir=config_dir)
    selected_generation = selected.generation if selected is not None else 0
    # A saved selection still prevents rollback, even if its files vanished
    if latest.generation < max(selected_generation, installer.PINNED_RELEASE_GENERATION):
        return False
    if latest.generation == installer.PINNED_RELEASE_GENERATION:
        return False
    if selected is not None and latest.generation == selected_generation:
        # Reoffer the exact same verified release if it needs reinstallation
        return (
            latest.pin == selected.pin
            and installer.installed_binary(selected.pin, config_dir=config_dir) is None
        )
    # The same commit can be built again, and republishing one build changes nothing
    return latest.pin != selected_build(config_dir=config_dir)


def select_installed_update(latest: VerifiedUpdate, *, config_dir: Path | None = None) -> None:
    """Activate a new verified runtime only after download and user consent."""
    verified = verify_document(latest.signed_document)
    if verified.pin != latest.pin or verified.generation != latest.generation:
        _reject('Rosemary update changed during installation')
    if not installer.installed_binary(latest.pin, config_dir=config_dir):
        _reject('Rosemary runtime is not installed and verified')
    if latest.generation <= installer.PINNED_RELEASE_GENERATION:
        _reject('Rosemary update would downgrade the bundled runtime')
    previous = selected_update(config_dir=config_dir)
    if previous is not None and latest.generation < previous.generation:
        _reject('Rosemary update rollback is not permitted')
    destination = _selection_path(config_dir)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        _reject('Rosemary update selection cannot be a symlink')
    handle, temporary = tempfile.mkstemp(prefix='.rosemary-selection-', dir=destination.parent)
    try:
        with os.fdopen(handle, 'wb') as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(latest.signed_document)
            out.flush()
            os.fsync(out.fileno())
        Path(temporary).replace(destination)
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink()
