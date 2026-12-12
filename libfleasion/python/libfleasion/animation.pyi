"""Roblox animations: poses for playback, rig detection, CurveAnimation and KeyframeSequence conversion, and R6 and R15 retargeting.

Every function takes a binary or XML document, gzipped or not, and returns
XML.
"""

from typing import Literal, final

__all__ = [
    'AnimationError',
    'Keyframe',
    'convert_rig',
    'detect_rig',
    'keyframes',
    'to_curves',
    'to_keyframes',
]

type _Rig = Literal['R6', 'R15', 'unknown']

class AnimationError(ValueError):
    """An animation could not be read or converted."""

@final
class Keyframe:
    """The poses of an animation at one moment."""

    @property
    def time(self) -> float:
        """Seconds from the start of the animation."""
    @property
    def poses(self) -> dict[str, list[float]]:
        """The transform of each posed part relative to its joint's rest pose, by part name.

        Each is twelve numbers: X, Y and Z, then the rotation matrix row by
        row.
        """

def keyframes(data: bytes) -> list[Keyframe]:
    """Read the keyframes of every KeyframeSequence and CurveAnimation in a document, for playback.

    Curves are sampled at their keys with each axis interpolated on its own.
    A part missing from a keyframe takes its pose from the keyframes around
    it, so every keyframe poses every part.

    Returns
    -------
    list[Keyframe]
        The keyframes, sorted by time. Empty if the document has no poses.

    Raises
    ------
    AnimationError
        If the data is not a Roblox document.
    """

def detect_rig(data: bytes, *, strict: bool = True) -> _Rig:
    """Tell which avatar rig an animation's poses move.

    Parameters
    ----------
    data
        The animation.
    strict
        Count only animations that pose nothing but player body parts, so a
        tool animation that also moves an arm is ``unknown``. Without it, any
        R6 or R15 body part decides the rig.

    Returns
    -------
    {'R6', 'R15', 'unknown'}
        The rig, or ``unknown`` if it is neither or the data can't be read.
    """

def to_keyframes(data: bytes) -> bytes:
    """Convert every CurveAnimation in a document to a KeyframeSequence.

    Each keyframe falls on a tick some curve has a key at, and poses every
    curved part there. Markers become KeyframeMarkers and facial curves
    NumberPoses.

    Returns
    -------
    bytes
        The document as XML.

    Raises
    ------
    AnimationError
        If the document has no animation of either kind.
    """

def to_curves(data: bytes) -> bytes:
    """Convert every KeyframeSequence in a document to a CurveAnimation.

    Each part of the first keyframe's pose tree gets a folder of position
    and XYZ Euler rotation curves, keyed at every keyframe that poses it.

    Returns
    -------
    bytes
        The document as XML.

    Raises
    ------
    AnimationError
        If the document has no animation of either kind.
    """

def convert_rig(data: bytes, target: str) -> bytes:
    """Retarget an animation's keyframes to the R6 or R15 rig.

    Each keyframe is posed on a reference rig of the other kind, and the
    target rig's joints are solved to put its parts in the same places.
    CurveAnimations are converted to keyframes first.

    Parameters
    ----------
    data
        The animation.
    target
        ``'R6'`` or ``'R15'``, such as a member of Fleasion's ``Rig``.

    Returns
    -------
    bytes
        The animation as an XML KeyframeSequence.

    Raises
    ------
    AnimationError
        If the document has no animation, or no keyframes.
    ValueError
        If `target` is not ``'R6'`` or ``'R15'``.
    """
