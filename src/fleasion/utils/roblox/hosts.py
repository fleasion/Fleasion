"""Which hosts belong to Roblox, and so may be sent the user's cookie."""

from __future__ import annotations

import re
from typing import Final

_ROBLOX_HOST: Final = re.compile(r'(?:[a-z0-9-]+\.)*roblox\.com', re.IGNORECASE)
"""Matches whole hostnames, as `example.com\\.roblox.com` ends like Roblox but may reach example.com."""


def is_roblox_host(hostname: str | None) -> bool:
    """Whether a hostname is roblox.com or one of its subdomains."""
    return hostname is not None and _ROBLOX_HOST.fullmatch(hostname) is not None
