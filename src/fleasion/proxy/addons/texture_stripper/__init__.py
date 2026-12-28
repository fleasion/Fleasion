"""Asset replacement rules applied to Roblox asset batches and CDN downloads.

``stripper`` is the entry point the proxy calls. The other modules each own
one part of the work:

- ``rules``, ``batch_request`` and ``batch_response`` rewrite batches
- ``routes`` and ``synthetic`` remember which CDN URL serves which replacement
- ``router``, ``textures``, ``meshes`` and ``animations`` convert replacements
- ``precheck`` keeps local copies of private replacement targets
"""

from __future__ import annotations

from .removals import REMOVED_ASSET_ERROR
from .routes import (
    ANY_RIG,
    AnimCandidate,
    AnimRoute,
    CdnMatch,
    RequiredRig,
    RouteAction,
    reset_live_routes,
)
from .stripper import DirectAction, TextureStripper
from .synthetic import is_synthetic_cdn_request, synthetic_cdn_path

__all__ = [
    'ANY_RIG',
    'AnimCandidate',
    'REMOVED_ASSET_ERROR',
    'AnimRoute',
    'CdnMatch',
    'DirectAction',
    'RequiredRig',
    'RouteAction',
    'TextureStripper',
    'is_synthetic_cdn_request',
    'reset_live_routes',
    'synthetic_cdn_path',
]
