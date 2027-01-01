"""Identifiers and states shared by the supported Linux Roblox clients.

Kept apart from the discovery code so callers can compare these values
without importing process scanning and Flatpak probing.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class LinuxClientKey(StrEnum):
    """Stable identifier of a supported Linux Roblox client."""

    SOBER = 'sober'
    """Sober, installed as a Flatpak."""

    MOCKTAIL = 'mocktail'
    """Mocktail, installed as a Flatpak or natively."""

    NIGHTCAP = 'nightcap'
    """Nightcap, a fork of Mocktail, installed as a Flatpak or natively."""

    NIGHTCAP_MAC = 'nightcap-mac'
    """Nightcap Mac, which runs macOS Roblox itself, without Rosemary."""

    CORDIAL = 'cordial'
    """Cordial, installed as a Flatpak or natively."""

    ROSEMARY = 'rosemary'
    """Rosemary running a Roblox.app that no launcher below manages."""

    QUADRA = 'quadra'
    """Quadra, which runs macOS Roblox through Rosemary."""

    NUTMEG = 'nutmeg'
    """Nutmeg, which runs macOS Roblox through Rosemary."""

    STUD = 'stud'
    """Stud, which runs macOS Roblox through Rosemary."""


ROSEMARY_CLIENT_KEYS: Final = frozenset(
    {
        LinuxClientKey.ROSEMARY,
        LinuxClientKey.QUADRA,
        LinuxClientKey.NUTMEG,
        LinuxClientKey.STUD,
    }
)
"""Every client that runs macOS Roblox through Rosemary."""


class LinuxClientRuntime(StrEnum):
    """How a Linux client is installed and launched."""

    FLATPAK = 'flatpak'
    """Installed and launched through Flatpak."""

    ROSEMARY = 'rosemary'
    """A Rosemary executable running a macOS Roblox.app bundle."""

    NATIVE = 'native'
    """A native executable with its own XDG directories."""


class RosemaryProxyStatus(StrEnum):
    """Whether a running Rosemary Player inherited Fleasion's proxy."""

    NOT_RUNNING = 'not_running'
    """No Rosemary Player is running."""

    CONFIGURED = 'configured'
    """A running Player's environment names Fleasion's proxy."""

    MISSING = 'missing'
    """A running Player's environment was readable but names no Fleasion proxy."""

    UNREADABLE = 'unreadable'
    """No running Player's environment could be read."""


SOBER_SESSION_IDENTITY: Final = 'sober-session'
"""Tags a Sober Player identity by its Flatpak session scope rather than a process."""
