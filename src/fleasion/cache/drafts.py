"""Edited documents kept for their assets, until the cache stores the asset again.

The structure viewer edits one asset at a time. Its edits are kept for
that asset when another is shown, and come back when it is shown again,
unless the cache has since replaced the asset.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fleasion.cache.rbxm.document import PreviewDocument

type _Key = tuple[str, object]
"""An asset's ID and type."""


@dataclass(frozen=True, slots=True)
class _Version:
    """An asset as the cache last stored it."""

    key: _Key
    """The asset's ID and type."""

    cached_at: str
    """When the cache stored the asset."""


@dataclass(frozen=True, slots=True)
class _Draft:
    """An edited document, and the version of the asset it was made from."""

    version: _Version
    document: PreviewDocument


def _version(asset: Mapping[str, object]) -> _Version:
    return _Version(
        (str(asset.get('id', '')), asset.get('type')), str(asset.get('cached_at') or '')
    )


class Drafts:
    """The edited documents of assets, by asset, and the asset on show."""

    def __init__(self) -> None:
        self._drafts: dict[_Key, _Draft] = {}
        self._shown: _Version | None = None

    @property
    def showing(self) -> bool:
        """Whether an asset is on show, whose edits `keep` keeps."""
        return self._shown is not None

    def show(self, asset: Mapping[str, object]) -> None:
        """Make an asset the one on show. Keep the edits of the one before first."""
        self._shown = _version(asset)

    def hide(self) -> None:
        """Show no asset, so no edits are kept until another is shown."""
        self._shown = None

    def keep(self, document: PreviewDocument | None) -> None:
        """Keep the edited document of the asset on show; None, for no edits, keeps nothing."""
        if self._shown is not None and document is not None:
            self._drafts[self._shown.key] = _Draft(self._shown, document)

    def get(self, asset: Mapping[str, object]) -> PreviewDocument | None:
        """An asset's edited document, unless the cache has stored the asset again since.

        A draft of an older version is dropped, and if it was of the asset on
        show, that asset's edits are no longer kept.
        """
        version = _version(asset)
        draft = self._drafts.get(version.key)
        if draft is None:
            return None
        if draft.version != version:
            del self._drafts[version.key]
            if self._shown is not None and self._shown.key == version.key:
                self._shown = None
            return None
        return draft.document
