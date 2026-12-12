"""Check libfleasion.animation's bindings, which replaced Fleasion's Python animation tools.

Before the switch, retargeting, curve and keyframe conversion, playback poses
and rig detection were checked against the Python tools on generated R6 and
R15 animations, by pose.
"""

from __future__ import annotations

import gzip

import pytest
from libfleasion import animation, rbx

from fleasion.utils.animation.rig import Rig

_IDENTITY = {'X': 0.0, 'Y': 0.0, 'Z': 0.0, 'R00': 1.0, 'R11': 1.0, 'R22': 1.0}


def _sequence(parts: list[str], times: list[float]) -> bytes:
    """A binary KeyframeSequence posing each part, one unit up, at each time."""
    document = rbx.Document()
    sequence = document.create('KeyframeSequence')
    sequence.set_property('Name', 'String', 'Wave')
    for time in times:
        keyframe = document.create('Keyframe', parent=sequence)
        keyframe.set_property('Time', 'Float32', time)
        root = document.create('Pose', parent=keyframe)
        root.set_property('Name', 'String', 'HumanoidRootPart')
        root.set_property('CFrame', 'CFrame', _IDENTITY)
        root.set_property('Weight', 'Float32', 0.0)
        for part in parts:
            pose = document.create('Pose', parent=root)
            pose.set_property('Name', 'String', part)
            pose.set_property('CFrame', 'CFrame', {**_IDENTITY, 'Y': 1.0})
            pose.set_property('Weight', 'Float32', 1.0)
    return document.to_rbxm()


def test_keyframes_pose_parts_for_playback() -> None:
    keyframes = animation.keyframes(gzip.compress(_sequence(['Head'], [0.5, 0.0])))
    assert [keyframe.time for keyframe in keyframes] == [0.0, 0.5]
    assert keyframes[0].poses == {
        'Head': [0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    }


def test_rigs_are_plain_strings_that_fleasion_rig_accepts() -> None:
    r6 = _sequence(['Torso', 'Left Arm'], [0.0])
    tool = _sequence(['Left Arm', 'Handle'], [0.0])
    assert Rig(animation.detect_rig(r6)) is Rig.R6
    assert animation.detect_rig(tool) == 'unknown'
    assert animation.detect_rig(tool, strict=False) == 'R6'
    assert animation.detect_rig(b'not an animation') == 'unknown'


def test_retargeting_takes_a_rig_and_returns_xml() -> None:
    converted = animation.convert_rig(_sequence(['Torso', 'Left Arm'], [0.0]), Rig.R15)
    assert rbx.classify(converted) == 'rbxmx'
    assert animation.detect_rig(converted) == 'R15'
    with pytest.raises(ValueError, match="'R6' or 'R15'"):
        animation.convert_rig(converted, 'unknown')


def test_curves_and_keyframes_convert_both_ways() -> None:
    curves = animation.to_curves(_sequence(['Head'], [0.0, 1.0]))
    classes = {instance.class_name for instance in rbx.Document.read(curves).instances}
    assert {'CurveAnimation', 'Folder', 'Vector3Curve', 'EulerRotationCurve', 'FloatCurve'} <= classes

    keyframes = animation.keyframes(animation.to_keyframes(curves))
    assert [keyframe.time for keyframe in keyframes] == [0.0, 1.0]
    assert keyframes[1].poses['Head'][1] == pytest.approx(1.0)


def test_documents_without_animations_raise_animation_errors() -> None:
    model = rbx.Document()
    model.create('Model')
    with pytest.raises(animation.AnimationError, match='no KeyframeSequence'):
        animation.to_curves(model.to_rbxm())
    with pytest.raises(animation.AnimationError):
        animation.keyframes(b'not a document')
