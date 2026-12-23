"""Downloading scrapes, and keeping the ones already opened."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from typing import TYPE_CHECKING, cast

from fleasion.utils import PREJSONS_DIR, log_buffer
from fleasion.utils.net.http import http_get

if TYPE_CHECKING:
    from pathlib import Path

    from fleasion.prejsons.catalog import Catalog
    from fleasion.utils.formats.json_types import JsonValue

SCRAPES_DIR = PREJSONS_DIR / 'scrapes'

_PINNED_URL = re.compile(r'https://raw\.githubusercontent\.com/[^/]+/[^/]+/[0-9a-f]{40}/.+')
"""A file at one commit, which never changes."""


def _saved_file(url: str) -> Path:
    return SCRAPES_DIR / f'{hashlib.sha256(url.encode()).hexdigest()}.json'


def load_scrape(url: str) -> JsonValue:
    """Return a scrape, downloading it unless this exact version was opened before.

    Raises
    ------
    OSError, ValueError, HTTPException
        The download failed or isn't JSON.
    """
    saved = _saved_file(url) if _PINNED_URL.fullmatch(url) else None
    if saved is not None:
        with contextlib.suppress(OSError, ValueError):
            return cast('JsonValue', json.loads(saved.read_bytes()))

    data = http_get(url)
    scrape = cast('JsonValue', json.loads(data))

    if saved is not None:
        try:
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(data)
        except OSError as exc:
            log_buffer.log('PreJsons', f'Could not save a scrape: {exc}')
    return scrape


def forget_old_scrapes(catalog: Catalog) -> None:
    """Delete saved scrapes the catalogue no longer links to."""
    urls = (url for game in catalog.games for url in (game.originals, game.replacements) if url)
    current = {_saved_file(url) for url in urls}

    try:
        for saved in SCRAPES_DIR.glob('*.json'):
            if saved not in current:
                saved.unlink(missing_ok=True)
    except OSError as exc:
        log_buffer.log('PreJsons', f'Could not delete an old scrape: {exc}')
