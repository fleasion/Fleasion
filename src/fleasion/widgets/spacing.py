"""Spacing shared by native and Glass widgets."""

from __future__ import annotations

from typing import Final

GAP: Final = 6
PANEL_PADDING: Final = 12
PANEL_MARGINS: Final = (PANEL_PADDING, PANEL_PADDING, PANEL_PADDING, PANEL_PADDING)
CONTROL_PADDING: Final = 4
CONTROL_HEIGHT: Final = 28

# Tooltips are small labels: shorter than a control and padded wider than tall
TOOLTIP_PADDING_V: Final = CONTROL_PADDING
TOOLTIP_PADDING_H: Final = CONTROL_PADDING * 2

# Splitter handles leave room on both sides of their grip
SPLITTER_WIDTH: Final = 10

type Margins = tuple[int, int, int, int]

# Under Glass, dashboard pages start right below the title bar, whose gap under
# the tabs matches the one above them. Their sides keep the panels' breathing room
GLASS_PAGE_INSET: Final = PANEL_PADDING


def page_content_margins(*, glass: bool) -> Margins:
    """Margins of the Replacer and Scraper pages, whose sections meet the edges in Fusion."""
    if glass:
        return (GLASS_PAGE_INSET, 0, GLASS_PAGE_INSET, 4)
    return (0, 0, 0, 0)


def panel_page_margins(*, glass: bool) -> Margins:
    """Margins of the dashboard pages that pad their panels on every side."""
    if glass:
        return (GLASS_PAGE_INSET, 0, GLASS_PAGE_INSET, PANEL_PADDING)
    return PANEL_MARGINS
