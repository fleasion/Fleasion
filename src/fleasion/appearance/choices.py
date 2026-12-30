"""Widget style choices."""

from __future__ import annotations

from typing import Final, Literal

# Widget style
type AppearanceStyle = Literal['Fusion', 'Glass']

STYLES: Final[tuple[AppearanceStyle, ...]] = ('Fusion', 'Glass')
DEFAULT_STYLE: Final[AppearanceStyle] = 'Glass'


def appearance_style(value: object) -> AppearanceStyle:
    """Validate a saved style, falling back to the default."""
    for style in STYLES:
        if style == value:
            return style
    return DEFAULT_STYLE
