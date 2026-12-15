"""Check that the scene viewport frees its display lists and swaps scenes without rebuilding."""

from __future__ import annotations

import os

import pytest
from libfleasion import animation, mesh, rbx
from PySide6.QtWidgets import QApplication

from fleasion.widgets.preview.scene import MeshScene, RigScene
from fleasion.widgets.scene import viewport as viewport_module
from fleasion.widgets.scene.viewport import SceneMesh, SceneViewport


@pytest.fixture
def app() -> QApplication:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


def _cube() -> mesh.Geometry:
    return mesh.Geometry.cuboid(rbx.Vector3(1.0, 1.0, 1.0))


def _walk() -> bytes:
    document = rbx.Document()
    sequence = document.create('KeyframeSequence')
    for time in (0.0, 1.0):
        keyframe = document.create('Keyframe', parent=sequence)
        keyframe.set_property('Time', time)
        root = document.create('Pose', parent=keyframe)
        root.set_property('Name', 'HumanoidRootPart')
        torso = document.create('Pose', parent=root)
        torso.set_property('Name', 'Torso')
        torso.set_property('CFrame', rbx.CFrame())
    return document.to_rbxm()


def test_release_display_lists_deletes_every_cached_list(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    del app
    deleted: list[tuple[int, int]] = []

    def delete_lists(display_list: int, count: int) -> None:
        deleted.append((display_list, count))

    monkeypatch.setattr(viewport_module.GL, 'glDeleteLists', delete_lists)
    viewport = SceneViewport()
    monkeypatch.setattr(viewport, 'context', lambda: object())
    monkeypatch.setattr(viewport, 'makeCurrent', lambda: True)
    monkeypatch.setattr(viewport, 'doneCurrent', lambda: None)
    lists = vars(viewport)['_display_lists']
    lists[SceneMesh(_cube())] = 17
    lists[SceneMesh(_cube())] = 23

    viewport.release_display_lists()

    assert sorted(deleted) == [(17, 1), (23, 1)]
    assert not lists


def test_a_new_scene_keeps_rig_meshes_and_drops_the_rest(app: QApplication) -> None:
    del app
    viewport = SceneViewport()
    mesh_scene = MeshScene(_cube())
    rig_scene = RigScene(animation.Playback.read(_walk()))
    lists = vars(viewport)['_display_lists']
    stale = vars(viewport)['_stale_lists']
    lists.update({scene_mesh: index for index, scene_mesh in enumerate(mesh_scene.meshes, 1)})
    lists.update({scene_mesh: index for index, scene_mesh in enumerate(rig_scene.meshes, 10)})

    # Moving to another mesh frees the old mesh's list but keeps the rig's
    viewport.set_scene(MeshScene(_cube()))
    assert stale == [1]
    assert all(scene_mesh in lists for scene_mesh in rig_scene.meshes)

    # Every animation of a rig draws the same part meshes
    again = RigScene(animation.Playback.read(_walk()))
    assert list(again.meshes) == list(rig_scene.meshes)


def test_a_slow_scene_load_keeps_the_scene_on_show(app: QApplication) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent

    from fleasion.cache.asset_content import AssetContent
    from fleasion.cache.preview.content import PreviewAsset
    from fleasion.localization import tr
    from fleasion.widgets.preview.panel import PreviewPanel
    from fleasion.widgets.preview.scene import ScenePreview

    panel = PreviewPanel(placeholder='')
    timer = vars(panel)['_loading_timer']
    try:
        panel._show_playback(animation.Playback.read(_walk()))  # pyright: ignore[reportPrivateUsage]
        scene = panel.stack.currentWidget()
        assert isinstance(scene, ScenePreview)

        # The loading delay passes while the next animation decodes: the scene stays
        panel.show_asset(PreviewAsset(_walk(), AssetContent.ANIMATION))
        timer.timeout.emit()
        assert panel.stack.currentWidget() is scene
        assert panel.loading_label.isHidden()
        assert scene.stats_label.text() == tr('ui.cache.cache_viewer.loading')
        assert not scene.play_button.isVisibleTo(scene)

        # Any other page is still covered
        panel.show_text('text')
        panel.show_asset(PreviewAsset(_walk(), AssetContent.ANIMATION))
        timer.timeout.emit()
        assert not panel.loading_label.isHidden()
    finally:
        # The decodes end and report back before the panel goes, as in the app
        panel.shutdown()
        app.processEvents()
        panel.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
