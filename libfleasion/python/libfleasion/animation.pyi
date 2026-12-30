"""Roblox animations: poses for playback on a rig, rig detection, CurveAnimation and KeyframeSequence conversion, and R6 and R15 retargeting.

Every function takes a binary or XML document as the data itself or an
``os.PathLike`` such as a ``pathlib.Path``, which Rust opens and reads itself,
as Roblox delivers it: after a CDN metadata header or Zstandard or gzip
compression. A path that can't be read raises the matching ``OSError``,
except in `detect_rig`, which answers `Rig.UNKNOWN`. Results are XML, and every
converter can write its result to an ``out`` path instead of returning it.
"""

from collections.abc import Mapping
from enum import Enum
from typing import Final, final, overload

from . import mesh, rbx
from ._types import Path as _Path, Source as _Source

__all__ = [
    'CURVES_VERSION',
    'RIG_VERSION',
    'AnimationError',
    'Keyframe',
    'Playback',
    'Rig',
    'RigPart',
    'convert_rig',
    'detect_rig',
    'keyframes',
    'to_curves',
    'to_keyframes',
]

CURVES_VERSION: Final[bytes]
"""Names what `to_curves` writes.

It changes whenever the curves written for the same animation would, so
caches of converted files can be keyed on it.
"""

RIG_VERSION: Final[bytes]
"""Names what `convert_rig` writes, for caches of converted files as `CURVES_VERSION` is."""

class AnimationError(ValueError):
    """An animation could not be read or converted."""

class Rig(Enum):
    """The avatar rig an animation moves.

    Each value, which ``str()`` also gives, is ``'R6'``, ``'R15'`` or
    ``'unknown'``.
    """

    R6 = 'R6'
    """The classic six-part rig."""

    R15 = 'R15'
    """The fifteen-part rig."""

    UNKNOWN = 'unknown'
    """Not a player rig, or the poses could not be read."""

@final
class Keyframe:
    """The poses of an animation at one moment."""

    @property
    def time(self) -> float:
        """Seconds from the start of the animation."""
    @property
    def poses(self) -> dict[str, rbx.CFrame]:
        """The transform of each posed part relative to its joint's rest pose, by part name."""

@final
class RigPart:
    """A part of a rig, as playback places it."""

    @property
    def name(self) -> str:
        """The part's name, which the animation's poses use."""
    @property
    def size(self) -> rbx.Vector3:
        """The part's size in studs."""
    @property
    def transparency(self) -> float:
        """How see-through Roblox draws the part, from 0 for opaque to 1 for invisible, as the HumanoidRootPart is."""
    @property
    def color(self) -> rbx.Color3:
        """The part's color. Its mesh is white, for a viewer to draw in this color or any other."""
    @property
    def geometry(self) -> mesh.Geometry:
        """The triangles to draw the part with, in its own space: its body part's mesh, or a box of its size."""
    def __eq__(self, other: object, /) -> bool: ...

@final
class Playback:
    """An animation's keyframes on a rig, posing every part at any moment.

    A rig model's parts are its instances with a size and a CFrame, and its
    Motor6D joints hang each part from another, down from the root part.
    The R6 and R15 rigs are built in, with a mesh for each body part.
    Poses between keyframes interpolate positions in a line and rotations
    along the shorter arc, at the pace of the earlier pose's easing.
    """

    @staticmethod
    def read(source: _Source, *, rigs: Mapping[Rig, _Source] | None = None) -> Playback:
        """Play an animation on a model of the rig its poses move.

        Parameters
        ----------
        source
            The animation: a KeyframeSequence or CurveAnimation document.
        rigs
            A model document of each rig, R6 or R15, in place of the built-in
            one. An animation of neither rig poses a loose block for each
            posed part instead.

        Raises
        ------
        AnimationError
            If the animation or rig document is malformed, the animation has
            no keyframes, or the rig document has no parts.
        """
    @property
    def parts(self) -> list[RigPart]:
        """The rig's parts, in the order `transforms` gives them."""
    @property
    def rig(self) -> Rig:
        """The rig the parts belong to, or `Rig.UNKNOWN` for loose blocks."""
    @property
    def duration(self) -> float:
        """The time of the last keyframe, in seconds."""
    def transforms(self, time: float) -> bytes:
        """Place every part at a moment of the animation.

        Parameters
        ----------
        time
            Seconds from the start, clamped to the animation. Not a number
            counts as the start.

        Returns
        -------
        bytes
            Sixteen native-endian ``float32`` values per part, in `parts`
            order: its world transform as a 4x4 matrix in OpenGL's
            column-major order, ready for ``glMultMatrixf``. A part no joint
            reaches from the root stays at rest.
        """

def keyframes(source: _Source) -> list[Keyframe]:
    """Read the keyframes of every KeyframeSequence and CurveAnimation in a document, for playback.

    Curves are sampled at their keys with each axis interpolated on its own,
    and between keys where a line would not follow them. A part missing from
    a keyframe takes its pose from the keyframes around it, so every keyframe
    poses every part.

    Returns
    -------
    list[Keyframe]
        The keyframes, sorted by time. Empty if the document has no poses.

    Raises
    ------
    AnimationError
        If the data is not a Roblox document, or is nested too deeply or has too
        many poses for any real animation.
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
    curved part there. Where poses alone would not follow a curve, such as a
    spline or more than half a turn, keyframes are added between its keys.
    Markers become KeyframeMarkers and facial curves NumberPoses.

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
        If the document has no animation of either kind, or is nested too deeply
        or has too many poses for any real animation.
    """

@overload
def to_keyframes(source: _Source, *, out: _Path) -> None: ...
@overload
def to_curves(source: _Source, *, rig: Rig | None = None, out: None = None) -> bytes:
    """Convert every KeyframeSequence in a document to a CurveAnimation.

    Each part any keyframe poses gets a folder of position and XYZ Euler
    rotation curves, keyed at every keyframe that poses it, with more keys
    where its easing is curved, in the tree the keyframes' poses make
    together. A dynamic head's facial controls get a curve each in its
    ``FaceControls`` folder, and keyframe markers become a MarkerCurve per
    event name, so the events still fire.

    Parameters
    ----------
    source
        The document, as data or a path.
    rig
        `Rig.R6` or `Rig.R15` to retarget an animation of the other player
        rig to it first, as `convert_rig` does. An animation of the same rig,
        or of no player rig, is converted as it is.
    out
        A path to write the XML to instead, creating missing directories.

    Returns
    -------
    bytes | None
        The document as XML, or None once it is written to `out`.

    Raises
    ------
    AnimationError
        If the document has no animation of either kind, or is nested too deeply
        or has too many poses for any real animation.
    """

@overload
def to_curves(source: _Source, *, rig: Rig | None = None, out: _Path) -> None: ...
@overload
def convert_rig(source: _Source, target: Rig, *, out: None = None) -> bytes:
    """Retarget an animation's keyframes to the R6 or R15 rig.

    Each keyframe is posed on a reference rig of the other kind, and the
    target rig's joints are solved to put its parts in the same places.
    CurveAnimations are converted to keyframes first. A part the animation
    poses in only some keyframes moves on between them, one it never poses has
    no weight, and facial controls stay on the head. Where parts that move with
    different easing decide one pose, keyframes are added to follow them.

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
        If the document has no animation or no keyframes, `target` is
        `Rig.UNKNOWN`, or the document is nested too deeply or has too many
        poses for any real animation.
    """

@overload
def convert_rig(source: _Source, target: Rig, *, out: _Path) -> None: ...
