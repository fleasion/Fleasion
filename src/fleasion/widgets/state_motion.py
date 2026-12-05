"""Short fades between the resting, hover and pressed looks of a control.

A paint routine asks for a channel's level, such as ``hover`` or ``press``,
together with whether the control is in that state right now. The level
follows that state over a few frames, and each step repaints the widget, so
every source of a state change animates the same way: the pointer, the
keyboard, ``setDown()`` or a check.

Levels run from 0 (out of the state) to 1 (fully in it). Widgets that have
never entered a state keep no animation at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Final

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QObject, QVariantAnimation
from PySide6.QtGui import QColor
from shiboken6 import getCppPointer, isValid

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget


@dataclass(frozen=True, slots=True)
class Fade:
    """How one channel moves between its levels.

    Parameters
    ----------
    rise
        Milliseconds to reach the state.
    fall
        Milliseconds to leave it again.
    floor
        The lowest level a fall starts from, so a click that is over before the
        rise gets anywhere still shows a brief pulse.
    """

    rise: int
    fall: int
    floor: float = 0.0


# Hover eases in quickly and lingers a moment on the way out
HOVER: Final = Fade(rise=90, fall=180)

# A press lands almost at once and settles back soon after release
PRESS: Final = Fade(rise=40, fall=170, floor=0.5)

_EASING: Final = QEasingCurve.Type.OutCubic


def blend(start: QColor, end: QColor, amount: float) -> QColor:
    """Blend two colours by a level, alpha included; 0 keeps `start` and 1 gives `end`."""
    if amount <= 0:
        return QColor(start)
    if amount >= 1:
        return QColor(end)
    return QColor.fromRgbF(
        start.redF() + (end.redF() - start.redF()) * amount,
        start.greenF() + (end.greenF() - start.greenF()) * amount,
        start.blueF() + (end.blueF() - start.blueF()) * amount,
        start.alphaF() + (end.alphaF() - start.alphaF()) * amount,
    )


#
# Channels
#


class _Channel:
    """One animated level of a widget."""

    __slots__ = ('animation', 'on')

    def __init__(self, motion: _Motion) -> None:
        self.on = False
        self.animation = QVariantAnimation(motion)
        self.animation.setEasingCurve(_EASING)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(0.0)
        self.animation.valueChanged.connect(motion.repaint)

    def level(self) -> float:
        if self.animation.state() == QAbstractAnimation.State.Running:
            return float(self.animation.currentValue())
        return float(self.animation.endValue())

    def head(self, *, on: bool, fade: Fade) -> None:
        current = self.level()
        if on:
            target, duration = 1.0, fade.rise
        else:
            target, duration = 0.0, fade.fall
            current = max(current, fade.floor)

        # Durations shrink with the distance left, so a reversal midway takes no longer
        # than the rest of the way back
        self.on = on
        self.animation.stop()
        self.animation.setDuration(max(1, round(duration * abs(target - current))))
        self.animation.setStartValue(current)
        self.animation.setEndValue(target)
        self.animation.start()


class _Motion(QObject):
    """The channels of one widget, owned by it so they go when it does."""

    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget)
        self._widget = widget
        self.channels: dict[str, _Channel] = {}

    def repaint(self) -> None:
        if isValid(self._widget):
            self._widget.update()

    def running(self) -> bool:
        return any(
            channel.animation.state() == QAbstractAnimation.State.Running
            for channel in self.channels.values()
        )


# Keyed by the C++ address, which outlives the Python wrappers Qt hands out for
# widgets it created itself, such as the buttons of a QDialogButtonBox
_motions: dict[int, _Motion] = {}


def _key(widget: QWidget) -> int:
    return getCppPointer(widget)[0]


def _motion(widget: QWidget, *, create: bool) -> _Motion | None:
    key = _key(widget)
    motion = _motions.get(key)
    if motion is not None and isValid(motion):
        return motion
    if not create:
        return None

    motion = _Motion(widget)
    _motions[key] = motion
    motion.destroyed.connect(partial(_motions.pop, key, None))
    return motion


def level(widget: QWidget | None, channel: str, *, on: bool, fade: Fade) -> float:
    """The channel's level for this paint, heading for 1 while `on` and 0 otherwise.

    Parameters
    ----------
    widget
        The control being painted; None paints the state without a fade.
    channel
        The state, such as ``hover`` or ``press``.
    on
        Whether the control is in that state now.
    fade
        How the level moves when the state changes.
    """
    if widget is None or not isValid(widget):
        return 1.0 if on else 0.0

    # A control that has never entered the state needs nothing tracked
    motion = _motion(widget, create=on)
    if motion is None:
        return 0.0

    tracked = motion.channels.get(channel)
    if tracked is None:
        tracked = motion.channels[channel] = _Channel(motion)
    if tracked.on != on:
        tracked.head(on=on, fade=fade)
    return tracked.level()


def peek(widget: QWidget | None, channel: str, *, on: bool) -> float:
    """A channel's level without moving it, for parts painted after the one that does."""
    if widget is None or not isValid(widget):
        return 1.0 if on else 0.0
    motion = _motion(widget, create=False)
    tracked = motion.channels.get(channel) if motion is not None else None
    if tracked is None:
        return 1.0 if on else 0.0
    return tracked.level()


def animating(widget: QWidget | None) -> bool:
    """Whether any channel of the widget is between levels."""
    if widget is None or not isValid(widget):
        return False
    motion = _motion(widget, create=False)
    return motion is not None and motion.running()
