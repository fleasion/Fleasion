from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from fleasion.widgets.preview.rbxm_tree import RbxmPreviewWidget
from libfleasion import rbx

if TYPE_CHECKING:
    import pytest


def test_preview_preserves_service_flags_and_validates_property_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    document = rbx.Document()
    document.create('HttpService').is_service = True
    preview = RbxmPreviewWidget()
    try:
        preview.load_bytes(document.to_rbxm())
        answers = iter(['Bad', 'no_such_type', 'Frame', 'CoordinateFrame'])
        warnings: list[str] = []

        def answer(*_args: object, **_kwargs: object) -> tuple[str, bool]:
            return next(answers), True

        def warn(_parent: object, _title: str, text: str) -> None:
            warnings.append(text)

        monkeypatch.setattr(QInputDialog, 'getText', answer)
        monkeypatch.setattr(QMessageBox, 'warning', warn)
        preview.add_property_btn.click()
        assert warnings and 'no_such_type' in warnings[0]
        assert not preview.is_modified()
        preview.add_property_btn.click()
        assert preview.is_modified()
        assert preview.document is not None
        restored = rbx.Document.read(preview.document.to_rbxm())
        assert restored.roots[0].is_service
        assert 'Bad' not in restored.roots[0].properties
        assert restored.roots[0].properties['Frame'].format is rbx.Format.CFrame
    finally:
        preview.close()
        app.processEvents()
