"""Glass push and tool buttons: rounded panes that respond to the pointer.

One neutral highlight carries hover and press: the pane deepens a step under
the pointer and another while pressed, easing between them, and its bright top
edge dims as if pushed in. Even a short click reads as a response, and it never
flashes a second colour.

Accent stays for what it marks elsewhere: the default button, checked toggles,
and focus, which shows as an accent rim only after keyboard navigation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QPushButton, QStyle, QStyleOptionButton

from fleasion.widgets.focus_rings import keyboard_focus
from fleasion.widgets.state_motion import HOVER, PRESS, animating, blend, level, peek

from .panes import paint_pane
from .style import glass_colors

if TYPE_CHECKING:
    from collections.abc import Callable

    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QStyleOption, QWidget

    from .style import GlassColors


_State = QStyle.StateFlag

_RADIUS: Final = 8.0

# Resting labels on flat buttons recede until the pointer reaches them
_FLAT_LABEL_ALPHA: Final = 0.62


@dataclass(frozen=True, slots=True)
class _Steps:
    """Alphas of one kind of button's tint at rest, under the pointer and pressed."""

    rest: float
    hover: float
    press: float
    side: float
    top: float
    top_hover: float


_STEPS: Final = _Steps(rest=0.06, hover=0.11, press=0.17, side=0.08, top=0.13, top_hover=0.20)
_FLAT_STEPS: Final = _Steps(rest=0.0, hover=0.09, press=0.15, side=0.0, top=0.0, top_hover=0.0)
_CHECKED_STEPS: Final = _Steps(
    rest=0.20, hover=0.26, press=0.34, side=0.45, top=0.50, top_hover=0.58
)

# How far the default button's accent lightens under the pointer and darkens when pressed
_DEFAULT_HOVER_LIGHTEN: Final = 0.08
_DEFAULT_PRESS_DARKEN: Final = 0.14


def _tint(color: QColor, alpha: float) -> QColor:
    tinted = QColor(color)
    tinted.setAlphaF(alpha)
    return tinted


def _state(option: QStyleOption) -> _State:
    return option.state  # pyright: ignore[reportAttributeAccessIssue] - Qt option field


#
# State
#


def _features(option: QStyleOption, widget: QWidget | None) -> tuple[bool, bool]:
    """Whether a push button is flat and whether it is the dialog's default button."""
    if isinstance(option, QStyleOptionButton):
        features = option.features
        return (
            bool(features & QStyleOptionButton.ButtonFeature.Flat),
            bool(features & QStyleOptionButton.ButtonFeature.DefaultButton),
        )
    if isinstance(widget, QPushButton):
        return widget.isFlat(), widget.isDefault()
    return False, False


def _hovered(state: _State) -> bool:
    return bool(state & _State.State_MouseOver and state & _State.State_Enabled)


def _pressed(state: _State) -> bool:
    return bool(state & _State.State_Sunken and state & _State.State_Enabled)


def _levels(state: _State, widget: QWidget | None) -> tuple[float, float]:
    """The hover and press levels of this paint, moving them towards the state."""
    hover = level(widget, 'hover', on=_hovered(state), fade=HOVER)
    press = level(widget, 'press', on=_pressed(state), fade=PRESS)
    return hover, press


def transitioning(option: QStyleOption, widget: QWidget | None) -> bool:
    """Follow a button's state; True while it fades, so it skips the pixmap cache."""
    _levels(_state(option), widget)
    return animating(widget)


#
# Colours
#


def _colors(
    colors: GlassColors,
    state: _State,
    *,
    flat: bool,
    default: bool,
    hover: float,
    press: float,
) -> tuple[QColor | None, QColor | None, QColor | None]:
    """Fill, side rim and top rim of a button; None leaves a part unpainted."""
    accent = colors.accent

    if not state & _State.State_Enabled:
        rim = _tint(colors.ink, 0.06)
        return _tint(colors.ink, 0.03), rim, rim

    # The default button is solid accent, lighter under the pointer and darker when pressed
    if default:
        fill = blend(accent, QColor('#ffffff'), _DEFAULT_HOVER_LIGHTEN * hover)
        fill = blend(fill, QColor('#000000'), _DEFAULT_PRESS_DARKEN * press)
        rim = _tint(colors.ink, 0.30)
        if keyboard_focus(state):
            rim = _tint(colors.ink, 0.95)
        return fill, rim, rim

    # A checked toggle is an accent pane, as tabs and selections are; otherwise
    # the pane is a tint of the ink, and flat buttons start from nothing
    checked = bool(state & _State.State_On)
    if checked:
        base = accent
        steps = _CHECKED_STEPS
    else:
        base = colors.ink
        steps = _FLAT_STEPS if flat else _STEPS

    # The same tint at three strengths, blended by how far each state has come in
    fill = blend(_tint(base, steps.rest), _tint(base, steps.hover), hover)
    fill = blend(fill, _tint(base, steps.press), press)

    # The rim brightens at the top under the pointer and dims when pushed in
    side = _tint(base, steps.side)
    top = blend(_tint(base, steps.top), _tint(base, steps.top_hover), hover)
    top = blend(top, side, press)

    # Keyboard focus outlines the whole button in the accent
    if keyboard_focus(state):
        side = top = _tint(accent, 0.95)

    return (
        fill if fill.alpha() else None,
        side if side.alpha() else None,
        top if top.alpha() else None,
    )


#
# Painting
#


def paint_button(painter: QPainter, option: QStyleOption, widget: QWidget | None) -> None:
    """Paint a push or tool button as a rounded glass pane."""
    flat, default = _features(option, widget)
    state = _state(option)
    hover, press = _levels(state, widget)
    fill, side, top = _colors(
        glass_colors(), state, flat=flat, default=default, hover=hover, press=press
    )

    # A brighter top edge blends into the sides below the corners
    paint_pane(painter, option.rect, _RADIUS, fill=fill, side=side, top=top)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field


def paint_flat_bevel(
    painter: QPainter,
    option: QStyleOption,
    widget: QWidget | None,
    fusion: Callable[[QStyleOption], None],
) -> bool:
    """Paint a flat button's pane, which Fusion skips unless the button is held down.

    Glass shows it under the pointer too, and lets a press fade out after release.
    Fusion still draws the rest of the bevel, such as a menu arrow
    """
    if not isinstance(option, QStyleOptionButton):
        return False
    if not option.features & QStyleOptionButton.ButtonFeature.Flat:
        return False

    paint_button(painter, option, widget)
    rest = QStyleOptionButton(option)
    rest.state = _state(option) & ~(_State.State_Sunken | _State.State_On)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    fusion(rest)
    return True


def label_option(option: QStyleOption, widget: QWidget | None) -> QStyleOption | None:
    """Text on the accent for the default button; flat labels brighten with the pointer."""
    if not isinstance(option, QStyleOptionButton):
        return None

    state = _state(option)
    flat, default = _features(option, widget)
    if not state & _State.State_Enabled:
        return None

    if default:
        text = glass_colors().accent_text
    elif flat and not state & _State.State_On:
        # The pane beneath has already moved the levels for this paint
        lift = max(
            peek(widget, 'hover', on=_hovered(state)), peek(widget, 'press', on=_pressed(state))
        )
        if lift >= 1:
            return None
        alpha = _FLAT_LABEL_ALPHA + (1 - _FLAT_LABEL_ALPHA) * lift
        text = _tint(option.palette.color(QPalette.ColorRole.ButtonText), alpha)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    else:
        return None

    changed = QStyleOptionButton(option)
    palette = QPalette(option.palette)  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    palette.setColor(QPalette.ColorRole.ButtonText, text)
    changed.palette = palette  # pyright: ignore[reportAttributeAccessIssue] - Qt option field
    return changed
