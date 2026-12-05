"""Glass buttons resolve overlapping states in a fixed order."""

from __future__ import annotations

from PySide6.QtWidgets import QStyle

from fleasion.gui.glass.buttons import _colors  # pyright: ignore[reportPrivateUsage]
from fleasion.gui.glass.style import glass_colors

_State = QStyle.StateFlag
_ENABLED = _State.State_Enabled
_KEYBOARD = _State.State_HasFocus | _State.State_KeyboardFocusChange


def test_disabled_wins_over_default_and_pressed() -> None:
    colors = glass_colors()
    state = _State.State_Sunken | _State.State_HasFocus
    fill, _side, _top = _colors(colors, state, flat=False, default=True, hover=0, press=1)
    assert fill is not None
    assert fill.alphaF() < 0.05


def test_default_is_accent_and_darkens_while_pressed() -> None:
    colors = glass_colors()
    resting, _side, _top = _colors(colors, _ENABLED, flat=False, default=True, hover=0, press=0)
    pressed, _side, _top = _colors(
        colors, _ENABLED | _State.State_Sunken, flat=False, default=True, hover=0, press=1
    )
    assert resting == colors.accent
    assert pressed is not None
    assert pressed.lightnessF() < colors.accent.lightnessF()


def test_keyboard_focus_rings_the_border_in_accent() -> None:
    colors = glass_colors()
    _fill, side, top = _colors(
        colors, _ENABLED | _KEYBOARD, flat=False, default=False, hover=0, press=0
    )
    assert side is not None
    assert top == side
    assert side.rgb() == colors.accent.rgb()


def test_focus_from_a_click_leaves_no_ring() -> None:
    colors = glass_colors()
    resting = _colors(colors, _ENABLED, flat=False, default=False, hover=0, press=0)
    clicked = _colors(
        colors, _ENABLED | _State.State_HasFocus, flat=False, default=False, hover=0, press=0
    )
    assert clicked == resting


def test_flat_buttons_show_nothing_until_hovered_or_pressed() -> None:
    colors = glass_colors()
    assert _colors(colors, _ENABLED, flat=True, default=False, hover=0, press=0) == (
        None,
        None,
        None,
    )

    hovered, _side, _top = _colors(
        colors, _ENABLED | _State.State_MouseOver, flat=True, default=False, hover=1, press=0
    )
    assert hovered is not None

    pressed, _side, _top = _colors(
        colors, _ENABLED | _State.State_Sunken, flat=True, default=False, hover=1, press=1
    )
    assert pressed is not None
    assert pressed.alphaF() > hovered.alphaF()


def test_checked_toggle_differs_from_a_press() -> None:
    colors = glass_colors()
    checked = _colors(colors, _ENABLED | _State.State_On, flat=False, default=False, hover=0, press=0)
    pressed = _colors(
        colors, _ENABLED | _State.State_Sunken, flat=False, default=False, hover=0, press=1
    )
    resting = _colors(colors, _ENABLED, flat=False, default=False, hover=0, press=0)
    assert checked != pressed
    assert checked != resting


def test_hover_blends_between_resting_and_hovered() -> None:
    colors = glass_colors()
    state = _ENABLED | _State.State_MouseOver
    rest, _side, _top = _colors(colors, state, flat=False, default=False, hover=0, press=0)
    half, _side, _top = _colors(colors, state, flat=False, default=False, hover=0.5, press=0)
    full, _side, _top = _colors(colors, state, flat=False, default=False, hover=1, press=0)
    assert rest is not None
    assert half is not None
    assert full is not None
    assert rest.alphaF() < half.alphaF() < full.alphaF()


def test_a_press_deepens_the_hover_tint_without_a_second_colour() -> None:
    colors = glass_colors()
    state = _ENABLED | _State.State_MouseOver | _State.State_Sunken
    hovered, _side, _top = _colors(colors, state, flat=False, default=False, hover=1, press=0)
    pressed, _side, _top = _colors(colors, state, flat=False, default=False, hover=1, press=1)
    assert hovered is not None
    assert pressed is not None
    assert pressed.rgb() == hovered.rgb() == colors.ink.rgb()
    assert pressed.alphaF() > hovered.alphaF()
