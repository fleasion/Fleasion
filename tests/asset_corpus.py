"""Real Roblox assets and differential checks, for porting Fleasion's tools to libfleasion.

Real assets can't be committed, so corpus tests read a local folder named by
the ``FLEASION_ASSET_CORPUS`` environment variable, such as Fleasion's own
cache folder, and skip when it is unset. Pytest points Fleasion's config at a
temporary folder, so the corpus is never found on its own.

While a tool exists both in Python and in libfleasion, `assert_same_outputs`
runs both over the same inputs and reports every input they disagree on.
"""

from __future__ import annotations

import gzip
import os
from compression import zstd
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable


CORPUS_ENVIRONMENT = 'FLEASION_ASSET_CORPUS'
"""The environment variable naming the corpus folder."""

_MAX_ASSET_SIZE = 256 * 1024 * 1024
"""Largest asset read from the corpus, after unwrapping, in bytes."""

_MAX_REPORTED_MISMATCHES = 20
"""How many disagreements `assert_same_outputs` lists before summarising."""

_MAX_REPR_LENGTH = 200
"""Longest output shown for one side of a disagreement."""


class AssetKind(StrEnum):
    """What a corpus asset is, by its leading bytes."""

    RBXM = 'rbxm'
    """A binary Roblox model or place."""

    RBXMX = 'rbxmx'
    """An XML Roblox model or place."""

    MESH = 'mesh'
    """A FileMesh, of any version."""

    KTX1 = 'ktx1'
    """A KTX 1 texture, possibly after a short prefix."""

    KTX2 = 'ktx2'
    """A KTX 2 texture, possibly after a short prefix."""

    OTHER = 'other'
    """Anything else, such as images, audio, fonts or JSON."""


@dataclass(frozen=True, slots=True)
class CorpusAsset:
    """One asset from the corpus, unwrapped from gzip or Zstandard."""

    path: Path
    """Where the asset is, for naming it in failures."""

    data: bytes
    """The asset's bytes, after unwrapping."""

    def __str__(self) -> str:
        return self.path.name


def _unwrap(data: bytes) -> bytes:
    """Remove the gzip or Zstandard wrapper the CDN or cache may have added."""
    if data.startswith(b'\x1f\x8b'):
        return gzip.decompress(data)
    if data.startswith(b'\x28\xb5\x2f\xfd'):
        return zstd.decompress(data)
    return data


def _kind(data: bytes) -> AssetKind:
    """Tell what an unwrapped asset is from its leading bytes."""
    head = data[:64]
    if head.startswith(b'<roblox!'):
        return AssetKind.RBXM
    if head.lstrip().startswith(b'<roblox'):
        return AssetKind.RBXMX
    if head.startswith(b'version '):
        return AssetKind.MESH

    # Some cached textures carry a short prefix before the KTX magic
    if b'\xabKTX 20\xbb\r\n\x1a\n' in head:
        return AssetKind.KTX2
    if b'\xabKTX 11\xbb\r\n\x1a\n' in head:
        return AssetKind.KTX1
    return AssetKind.OTHER


@cache
def _scan(root: Path) -> dict[AssetKind, tuple[CorpusAsset, ...]]:
    """Read and sort every asset under the corpus folder, once per session."""
    assets: dict[AssetKind, list[CorpusAsset]] = {kind: [] for kind in AssetKind}
    for path in sorted(root.rglob('*')):
        if not path.is_file() or path.stat().st_size > _MAX_ASSET_SIZE:
            continue

        # An asset that fails to unwrap is kept as it is, under OTHER
        raw = path.read_bytes()
        try:
            data = _unwrap(raw)
        except (OSError, EOFError, zstd.ZstdError):
            data = raw
        assets[_kind(data)].append(CorpusAsset(path, data))
    return {kind: tuple(found) for kind, found in assets.items()}


def corpus_assets(kind: AssetKind) -> tuple[CorpusAsset, ...]:
    """Every corpus asset of one kind, skipping the test without a corpus.

    Parameters
    ----------
    kind
        The kind of asset wanted.

    Returns
    -------
    tuple[CorpusAsset, ...]
        The assets, in path order, never empty.
    """
    folder = os.environ.get(CORPUS_ENVIRONMENT)
    if not folder:
        pytest.skip(f'set {CORPUS_ENVIRONMENT} to a folder of Roblox assets to run corpus checks')
    root = Path(folder)
    if not root.is_dir():
        pytest.fail(f'{CORPUS_ENVIRONMENT} is not a folder: {root}')

    assets = _scan(root.resolve())[kind]
    if not assets:
        pytest.skip(f'the corpus has no {kind} assets')
    return assets


@dataclass(frozen=True, slots=True)
class _Rejected:
    """An input one implementation raised on, which matches any other rejection."""

    error: Exception

    def __repr__(self) -> str:
        return f'raised {type(self.error).__name__}: {self.error}'


def _outcome[T, R](function: Callable[[T], R], item: T) -> R | _Rejected:
    try:
        return function(item)
    except Exception as error:  # ruff: ignore[blind-except] - Either side may reject an input in its own way
        return _Rejected(error)


def _short(value: object) -> str:
    text = repr(value)
    if len(text) <= _MAX_REPR_LENGTH:
        return text
    return f'{text[:_MAX_REPR_LENGTH]}... ({len(text)} characters)'


def assert_same_outputs[T, R](
    inputs: Iterable[T],
    reference: Callable[[T], R],
    candidate: Callable[[T], R],
) -> None:
    """Check that two implementations give the same output for every input.

    An input both raise on counts as a match, whatever they raise, since the
    two implementations report errors in their own ways. Every disagreement
    is collected before failing, so one run shows them all.

    Parameters
    ----------
    inputs
        The inputs, named in failures by their ``str()``.
    reference
        The implementation being replaced, usually the Python one.
    candidate
        The replacement, usually the libfleasion one.
    """
    checked = 0
    mismatches: list[str] = []
    for item in inputs:
        checked += 1
        expected = _outcome(reference, item)
        actual = _outcome(candidate, item)
        both_rejected = isinstance(expected, _Rejected) and isinstance(actual, _Rejected)
        if not both_rejected and expected != actual:
            mismatches.append(f'{item}: expected {_short(expected)}, got {_short(actual)}')

    if mismatches:
        shown = '\n'.join(mismatches[:_MAX_REPORTED_MISMATCHES])
        hidden = len(mismatches) - _MAX_REPORTED_MISMATCHES
        more = f'\n...and {hidden} more' if hidden > 0 else ''
        pytest.fail(f'{len(mismatches)} of {checked} inputs differ:\n{shown}{more}')
