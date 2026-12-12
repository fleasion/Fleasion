"""Roblox animations: poses for playback, rig detection, CurveAnimation and KeyframeSequence conversion, and R6 and R15 retargeting.

Every function takes a binary or XML document as the data itself or an
``os.PathLike`` such as a ``pathlib.Path``, which Rust opens and reads itself,
as Roblox delivers it: after a CDN metadata header or Zstandard or gzip
compression. A path that can't be read raises the matching ``OSError``,
except in `detect_rig`, which answers `Rig.UNKNOWN`. Results are XML, and every
converter can write its result to an ``out`` path instead of returning it.
"""

from os import PathLike
from typing import ClassVar, final, overload

from . import rbx

__all__ = [
    'AnimationError',
    'Keyframe',
    'Rig',
    'convert_rig',
    'detect_rig',
    'keyframes',
    'to_curves',
    'to_keyframes',
]

type _Path = str | PathLike[str]

type _Source = bytes | bytearray | PathLike[str]

class AnimationError(ValueError):
    """An animation could not be read or converted."""

@final
class Rig:
    """The avatar rig an animation moves.

    Members compare equal only to themselves and are hashable. ``str(rig)`` is
    ``'R6'``, ``'R15'`` or ``'unknown'``.
    """

    R6: ClassVar[Rig]
    """The classic six-part rig."""

    R15: ClassVar[Rig]
    """The fifteen-part rig."""

    UNKNOWN: ClassVar[Rig]
    """Not a player rig, or the poses could not be read."""

    def __eq__(self, other: object, /) -> bool: ...
    def __hash__(self) -> int: ...

@final
class Keyframe:
    """The poses of an animation at one moment."""

    @property
    def time(self) -> float:
        """Seconds from the start of the animation."""
    @property
    def poses(self) -> dict[str, rbx.CFrame]:
        """The transform of each posed part relative to its joint's rest pose, by part name."""

def keyframes(source: _Source) -> list[Keyframe]:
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

def detect_rig(source: _Source, *, strict: bool = True) -> Rig:
    """Tell which avatar rig an animation's poses move.

    Parameters
    ----------
    source
        The animation, as data or a path.
    strict
        Count only animations that pose nothing but player body parts, so a
        tool animation that also moves an arm is ``unknown``. Without it, any
        R6 or R15 body part decides the rig.

    Returns
    -------
    Rig
        The rig, or `Rig.UNKNOWN` if it is neither or the source can't be read.
    """

@overload
def to_keyframes(source: _Source, *, out: None = None) -> bytes:
    """Convert every CurveAnimation in a document to a KeyframeSequence.

    Each keyframe falls on a tick some curve has a key at, and poses every
    curved part there. Markers become KeyframeMarkers and facial curves
    NumberPoses.

    Parameters
    ----------
    source
        The document, as data or a path.
    out
        A path to write the XML to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The document as XML, or None once it is written to `out`.

    Raises
    ------
    AnimationError
        If the document has no animation of either kind.
    """

@overload
def to_keyframes(source: _Source, *, out: _Path) -> None: ...
@overload
def to_curves(source: _Source, *, out: None = None) -> bytes:
    """Convert every KeyframeSequence in a document to a CurveAnimation.

    Each part of the first keyframe's pose tree gets a folder of position
    and XYZ Euler rotation curves, keyed at every keyframe that poses it.

    Parameters
    ----------
    source
        The document, as data or a path.
    out
        A path to write the XML to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The document as XML, or None once it is written to `out`.

    Raises
    ------
    AnimationError
        If the document has no animation of either kind.
    """

@overload
def to_curves(source: _Source, *, out: _Path) -> None: ...
@overload
def convert_rig(source: _Source, target: Rig, *, out: None = None) -> bytes:
    """Retarget an animation's keyframes to the R6 or R15 rig.

    Each keyframe is posed on a reference rig of the other kind, and the
    target rig's joints are solved to put its parts in the same places.
    CurveAnimations are converted to keyframes first.

    Parameters
    ----------
    source
        The animation, as data or a path.
    target
        `Rig.R6` or `Rig.R15`.
    out
        A path to write the XML to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The animation as an XML KeyframeSequence, or None once it is written
        to `out`.

    Raises
    ------
    AnimationError
        If the document has no animation or no keyframes, or `target` is
        `Rig.UNKNOWN`.
    """

@overload
def convert_rig(source: _Source, target: Rig, *, out: _Path) -> None: ...
