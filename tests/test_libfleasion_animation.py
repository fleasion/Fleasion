"""Check libfleasion.animation's bindings, which replaced Fleasion's Python animation tools.

Before the switch, retargeting, curve and keyframe conversion, playback poses
and rig detection were checked against the Python tools on generated R6 and
R15 animations, by pose.
"""

from __future__ import annotations

import gzip

import pytest
from libfleasion import animation, asset, mesh, rbx

from libfleasion.animation import Rig

def _sequence(parts: list[str], times: list[float]) -> bytes:
    """A binary KeyframeSequence posing each part, one unit up, at each time."""
    document = rbx.Document()
    sequence = document.create('KeyframeSequence')
    sequence.set_property('Name', 'Wave')
    for time in times:
        keyframe = document.create('Keyframe', parent=sequence)
        keyframe.set_property('Time', time)
        root = document.create('Pose', parent=keyframe)
        root.set_property('Name', 'HumanoidRootPart')
        root.set_property('CFrame', rbx.CFrame())
        root.set_property('Weight', 0.0)
        for part in parts:
            pose = document.create('Pose', parent=root)
            pose.set_property('Name', part)
            pose.set_property('CFrame', rbx.CFrame(rbx.Vector3(0.0, 1.0)))
            pose.set_property('Weight', 1.0)
    return document.to_rbxm()


def test_keyframes_pose_parts_for_playback() -> None:
    keyframes = animation.keyframes(gzip.compress(_sequence(['Head'], [0.5, 0.0])))
    assert [keyframe.time for keyframe in keyframes] == [0.0, 0.5]
    assert keyframes[0].poses == {'Head': rbx.CFrame(rbx.Vector3(0.0, 1.0))}


def test_rigs_are_an_enum_with_plain_names() -> None:
    r6 = _sequence(['Torso', 'Left Arm'], [0.0])
    tool = _sequence(['Left Arm', 'Handle'], [0.0])
    assert animation.detect_rig(r6) == Rig.R6
    assert animation.detect_rig(tool) == Rig.UNKNOWN
    assert animation.detect_rig(tool, strict=False) == Rig.R6
    assert animation.detect_rig(b'not an animation') == Rig.UNKNOWN
    assert [str(rig) for rig in (Rig.R6, Rig.R15, Rig.UNKNOWN)] == ['R6', 'R15', 'unknown']
    assert len({Rig.R6, Rig.R6, Rig.R15}) == 2


def test_retargeting_takes_a_rig_and_returns_xml() -> None:
    converted = animation.convert_rig(_sequence(['Torso', 'Left Arm'], [0.0]), Rig.R15)
    assert asset.classify(converted) is asset.AssetKind.RBXMX
    assert animation.detect_rig(converted) == Rig.R15
    with pytest.raises(animation.AnimationError, match='R6 or R15'):
        animation.convert_rig(converted, Rig.UNKNOWN)
    with pytest.raises(TypeError):
        animation.convert_rig(converted, 'R6')  # pyright: ignore[reportArgumentType]


def test_retargeting_leaves_out_parts_the_animation_never_poses() -> None:
    converted = animation.convert_rig(_sequence(['Right Arm'], [0.0, 1.0]), Rig.R15)
    keyframes = animation.keyframes(converted)
    assert len(keyframes) == 2
    for keyframe in keyframes:
        assert set(keyframe.poses) == {'RightUpperArm', 'RightLowerArm', 'RightHand'}


def test_curves_and_keyframes_convert_both_ways() -> None:
    curves = animation.to_curves(_sequence(['Head'], [0.0, 1.0]))
    classes = {instance.class_name for instance in rbx.Document.read(curves).instances}
    assert {'CurveAnimation', 'Folder', 'Vector3Curve', 'EulerRotationCurve', 'FloatCurve'} <= classes

    keyframes = animation.keyframes(animation.to_keyframes(curves))
    assert [keyframe.time for keyframe in keyframes] == [0.0, 1.0]
    assert keyframes[1].poses['Head'].position.y == pytest.approx(1.0)


def test_documents_without_animations_raise_animation_errors() -> None:
    model = rbx.Document()
    model.create('Model')
    with pytest.raises(animation.AnimationError, match='no KeyframeSequence'):
        animation.to_curves(model.to_rbxm())
    with pytest.raises(animation.AnimationError):
        animation.keyframes(b'not a document')


def test_playback_poses_the_built_in_rigs() -> None:
    import numpy as np

    playback = animation.Playback.read(_sequence(['Torso', 'Left Arm'], [0.0, 1.0]))
    assert playback.rig == Rig.R6
    assert playback.duration == 1.0
    parts = {part.name: part for part in playback.parts}
    assert {'Torso', 'Left Arm', 'HumanoidRootPart'} <= set(parts)

    # Body parts come with their meshes, and the invisible root part is a box
    assert isinstance(parts['Left Arm'].geometry, mesh.Geometry)
    assert parts['Left Arm'].geometry.triangle_count > 12
    assert parts['Left Arm'].transparency == 0.0
    assert parts['HumanoidRootPart'].transparency == 1.0

    # Parts carry Roblox's colors, and their meshes are white to draw in any
    assert parts['Left Arm'].color == rbx.Color3(127 / 255, 127 / 255, 127 / 255)
    assert parts['HumanoidRootPart'].color == rbx.Color3(163 / 255, 162 / 255, 165 / 255)
    assert set(np.frombuffer(parts['Left Arm'].geometry.colors, dtype=np.float32)) == {1.0}
    assert parts['HumanoidRootPart'].geometry == mesh.Geometry.cuboid(
        parts['HumanoidRootPart'].size
    )

    matrices = np.frombuffer(playback.transforms(0.5), dtype=np.float32).reshape(-1, 4, 4)
    assert len(matrices) == len(parts)
    assert np.allclose(matrices[:, 3, 3], 1.0)

    # An animation of neither rig poses each part as a loose block
    blocks = animation.Playback.read(_sequence(['Sword'], [0.0]))
    assert blocks.rig == Rig.UNKNOWN
    assert [part.name for part in blocks.parts] == ['Sword']
    assert blocks.parts[0].size == rbx.Vector3(0.5, 0.5, 0.5)
    with pytest.raises(animation.AnimationError, match='no keyframes'):
        animation.Playback.read(_sequence([], [0.0]))


def test_curves_for_a_rig_retarget_the_other_rig_first() -> None:
    r6 = _sequence(['Torso', 'Left Arm'], [0.0, 1.0])
    assert animation.detect_rig(animation.to_curves(r6, rig=Rig.R15)) is Rig.R15
    assert animation.to_curves(r6, rig=Rig.R6) == animation.to_curves(r6)
