"""Edited documents stay with the asset they were made for, until the cache stores it again."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from fleasion.cache.drafts import Drafts

if TYPE_CHECKING:
    from fleasion.cache.rbxm.document import PreviewDocument

_A = {'id': '1', 'type': 38, 'cached_at': 't1'}
_B = {'id': '2', 'type': 38, 'cached_at': 't2'}
_EDITED_A = cast('PreviewDocument', object())


def test_edits_stay_with_their_asset_when_another_is_shown() -> None:
    drafts = Drafts()
    drafts.show(_A)
    drafts.keep(_EDITED_A)

    # Selecting B looks up its draft while A's edits are still on show
    drafts.keep(_EDITED_A)
    assert drafts.get(_B) is None
    drafts.show(_B)
    drafts.keep(None)

    assert drafts.get(_B) is None
    assert drafts.get(_A) is _EDITED_A


def test_a_draft_of_an_older_version_is_dropped() -> None:
    drafts = Drafts()
    drafts.show(_A)
    drafts.keep(_EDITED_A)

    recached = {**_A, 'cached_at': 't3'}
    assert drafts.get(recached) is None
    assert not drafts.showing

    # The edits on show are no longer kept for the replaced asset
    drafts.keep(_EDITED_A)
    assert drafts.get(_A) is None


def test_nothing_is_kept_while_no_asset_is_shown() -> None:
    drafts = Drafts()
    drafts.keep(_EDITED_A)
    drafts.show(_A)
    drafts.hide()
    drafts.keep(_EDITED_A)
    assert drafts.get(_A) is None
