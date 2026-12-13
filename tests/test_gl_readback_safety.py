"""OpenGL diagnostic sampling must not touch unresolved multisampled buffers."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from OpenGL import GL

from fleasion.widgets.scene.gl_format import multisampled_readback_skip_reason


@pytest.mark.parametrize('samples', [2, 4, 8])
def test_skip_multisample_pixel_readback(
    monkeypatch: pytest.MonkeyPatch, samples: int
) -> None:
    diagnostic_readback = MagicMock(side_effect=AssertionError('glReadPixels called'))
    def query_samples(_pname: int) -> int:
        return samples

    monkeypatch.setattr(GL, 'glGetIntegerv', query_samples)
    monkeypatch.setattr(GL, 'glReadPixels', diagnostic_readback)
    assert multisampled_readback_skip_reason() == (
        f'readback_skipped=multisampled_fbo(samples={samples})'
    )
    diagnostic_readback.assert_not_called()


def test_single_sample_readback_remains_available(monkeypatch: pytest.MonkeyPatch) -> None:
    def query_samples(_pname: int) -> int:
        return 0

    monkeypatch.setattr(GL, 'glGetIntegerv', query_samples)
    assert multisampled_readback_skip_reason() is None



def test_viewport_skips_invalid_multisample_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import cast

    from fleasion.widgets.scene import viewport
    from fleasion.widgets.scene.viewport import SceneViewport

    reason = 'readback_skipped=multisampled_fbo(samples=4)'

    class ViewportStub:
        def width(self) -> int:
            raise AssertionError('Readback attempted on multisampled FBO')

    monkeypatch.setattr(viewport, 'multisampled_readback_skip_reason', lambda: reason)
    sample = getattr(SceneViewport, '_sample_center_pixel')
    assert sample(cast('SceneViewport', ViewportStub())) == reason
