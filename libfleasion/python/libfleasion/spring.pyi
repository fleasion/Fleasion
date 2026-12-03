"""A damped spring solved in closed form, so it can be read or retargeted at any time."""

from typing import ClassVar, Final, Self, final

__all__ = ['DEFAULT_PRECISION', 'UNIT_PRECISION', 'Spring', 'SpringState', 'SpringTuning']

DEFAULT_PRECISION: Final[float]
"""Default precision of `Spring`, suited to values in pixels."""

UNIT_PRECISION: Final[float]
"""Precision of `Spring.unit`, finer than one step of 8-bit alpha."""

type _StateLike = SpringState | tuple[float, float]
type _TuningLike = SpringTuning | tuple[float, float]

@final
class SpringState:
    """Where a spring is and how fast it is moving, in units and units a second.

    Compares equal to another state with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, position: float, velocity: float) -> Self: ...
    @property
    def position(self) -> float:
        """Position in units."""
    @property
    def velocity(self) -> float:
        """Velocity in units a second."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float]: ...

@final
class SpringTuning:
    """How a spring moves.

    Compares equal to another tuning with the same values. Not hashable.
    """

    __hash__: ClassVar[None]  # pyright: ignore[reportIncompatibleMethodOverride]

    def __new__(cls, damping: float, speed: float) -> Self: ...
    @property
    def damping(self) -> float:
        """The damping ratio.

        Below 1 the spring overshoots and oscillates, 1 is critically damped,
        and above 1 it creeps into place without overshooting.
        """
    @property
    def speed(self) -> float:
        """The undamped angular frequency in radians per second; higher is snappier."""
    def __eq__(self, other: object, /) -> bool: ...
    def __getnewargs__(self) -> tuple[float, float]: ...

@final
class Spring:
    """A damped spring heading for a target.

    The motion is solved exactly rather than stepped, so the state at any time
    since the last rebase is a single evaluation, whatever the frame rate.

    Parameters
    ----------
    position
        Where the spring starts, at rest. The target starts here too.
    tuning
        How it moves; see `SpringTuning`. Defaults to a damping ratio and
        speed of 1.
    precision
        How close to the target, in units, counts as at rest; see `at_rest`.

    Raises
    ------
    ValueError
        If `precision` is not positive.
    """

    target: float
    """Where the spring is heading. Changing it keeps the last rebase."""

    @property
    def tuning(self) -> SpringTuning:
        """How the spring moves. Also accepts a ``(damping, speed)`` tuple."""
    @tuning.setter
    def tuning(self, value: _TuningLike, /) -> None: ...
    @property
    def precision(self) -> float:
        """How close to the target, in units, counts as at rest.

        Speed must also be below twice this, in units a second. Setting a value
        that is not positive raises `ValueError`.
        """
    @precision.setter
    def precision(self, value: float, /) -> None: ...
    @property
    def start(self) -> SpringState:
        """The state the spring was last rebased to."""
    def __new__(
        cls, position: float = 0.0, tuning: _TuningLike = ..., precision: float = 0.5
    ) -> Self: ...
    @staticmethod
    def unit(position: float = 0.0, tuning: _TuningLike = ...) -> Spring:
        """A spring for values between 0 and 1, such as opacity or progress.

        The same as `Spring` with a precision of `UNIT_PRECISION`. The value
        may still overshoot past either end.

        Parameters
        ----------
        position
            Where the spring starts, at rest. The target starts here too.
        tuning
            How it moves; see `SpringTuning`.
        """
    def evaluate(self, elapsed: float) -> SpringState:
        """The state `elapsed` seconds after the last rebase.

        Reading a state leaves the spring unchanged.

        Parameters
        ----------
        elapsed
            Seconds since the spring was last rebased.

        Returns
        -------
        SpringState
            The position and velocity at that time.

        Raises
        ------
        ZeroDivisionError
            If the tuning's speed is zero.
        OverflowError
            If an exponential overflows, as with a large negative `elapsed`.
        ValueError
            If the oscillation angle is infinite, as with an infinite `elapsed`.
        """
    def position_at(self, elapsed: float) -> float:
        """The position alone, `elapsed` seconds after the last rebase.

        Faster than `evaluate` when the velocity is not needed, as on most
        frames of an animation. Pair it with `approximate_duration` to know
        when to stop without calling `at_rest`.

        Parameters
        ----------
        elapsed
            Seconds since the spring was last rebased.

        Returns
        -------
        float
            The position at that time.

        Raises
        ------
        ZeroDivisionError, OverflowError, ValueError
            As for `evaluate`.
        """
    def rebase(self, state: _StateLike) -> None:
        """Restart the clock from this state, keeping the target and tuning.

        Parameters
        ----------
        state
            The new starting position and velocity, usually the latest state
            from `evaluate`, so a retargeted spring keeps its momentum.
        """
    def at_rest(self, state: _StateLike) -> bool:
        """Whether a state is close enough to the target and slow enough to stop.

        Parameters
        ----------
        state
            A position and velocity, usually from `evaluate`.

        Returns
        -------
        bool
            True when the distance to the target is below `precision` and the
            speed is below twice `precision` a second.
        """
    def approximate_duration(self) -> float:
        """Seconds after the last rebase from which the spring stays at rest.

        This is an upper bound, so it is never early. On typical interface
        springs it is a few milliseconds late, and at most about 0.2 seconds.

        Returns
        -------
        float
            Zero if the spring starts at rest, infinity if it never settles,
            as with no damping, and NaN if the target or state is NaN.
        """
