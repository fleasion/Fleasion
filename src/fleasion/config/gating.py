"""Settings limited by what this build can do."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate

if TYPE_CHECKING:
    from .settings import Settings


def proxy_supported() -> bool:
    """Whether this build can run the proxy; macOS builds need Rosemary for it."""
    return sys.platform != 'darwin' or macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE


def proxy_features_on(settings: Settings) -> bool:
    """The user's proxy preference, where this build can honour it."""
    return settings.proxy_features_enabled and proxy_supported()


def managed_rosemary_on(settings: Settings) -> bool:
    """Whether Fleasion manages Rosemary on macOS, where this build ships it."""
    return settings.macos_rosemary_enabled and macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
