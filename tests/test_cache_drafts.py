"""Edited documents stay with the asset they were made for, until the cache stores it again."""

from __future__ import annotations

from libfleasion import rbx

from fleasion.cache.drafts import Drafts

_A = {'id': '1', 'type': 38, 'cached_at': 't1'}
_B = {'id': '2', 'type': 38, 'cached_at': 't2'}
_EDITED_A = rbx.Document()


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


def test_the_panel_gives_no_document_for_an_asset_whose_structure_is_not_shown() -> None:
    import os

    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication

    from fleasion.cache.asset_content import AssetContent
    from fleasion.cache.preview.content import PreviewAsset
    from fleasion.widgets.preview.panel import PreviewPanel

    _app = QApplication.instance() or QApplication([])
    model = rbx.Document()
    model.create('Model')
    panel = PreviewPanel(placeholder='')
    try:
        # Model A is shown and edited
        panel.show_asset(PreviewAsset(model.to_rbxm(), AssetContent.DOCUMENT, asset_id='1'))
        panel.rbxm_viewer.set_dirty(dirty=True)
        assert panel.modified_document() is panel.rbxm_viewer.document

        # Asset B shows on another page, while the viewer still holds A
        panel.show_asset(PreviewAsset(b'not an image', AssetContent.BINARY, asset_id='2'))
        assert panel.modified_document() is None
    finally:
        panel.shutdown()
