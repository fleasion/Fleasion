"""The catalogue of prescraped games, published by the fleasion/scrape-catalog repository."""

from __future__ import annotations

from http.client import HTTPException
from typing import Literal

from pydantic import BaseModel, ConfigDict

from fleasion.utils import PREJSONS_DIR, format_count, log_buffer
from fleasion.utils.net.http import http_get

CATALOG_URL = 'https://github.com/fleasion/scrape-catalog/releases/latest/download/catalog.json'
CATALOG_FILE = PREJSONS_DIR / 'catalog.json'
"""The last catalogue that downloaded correctly."""


class Maintainer(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    github: str


class CatalogGame(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str

    place_id: int | None
    """None for a scrape that isn't tied to one game."""

    universe_id: int | None
    maintainers: tuple[Maintainer, ...]

    originals: str
    """URL of the game's asset IDs, pinned to a commit."""

    replacements: str | None
    """URL of its ready-made replacements, pinned to a commit."""


class Catalog(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: Literal[1]
    games: tuple[CatalogGame, ...]


def load_catalog() -> Catalog:
    """Download the catalogue, or reuse the last good one if that fails.

    Raises
    ------
    OSError, ValueError, HTTPException
        The download failed and there is no earlier catalogue.
    """
    try:
        data = http_get(CATALOG_URL)
        catalog = Catalog.model_validate_json(data)
    except (OSError, ValueError, HTTPException) as exc:
        log_buffer.log('PreJsons', f'Could not download the catalogue: {exc}')
        try:
            return Catalog.model_validate_json(CATALOG_FILE.read_bytes())
        except OSError, ValueError:
            raise exc from None

    log_buffer.log('PreJsons', f'The catalogue has {format_count(catalog.games, "game")}')
    try:
        CATALOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        CATALOG_FILE.write_bytes(data)
    except OSError as exc:
        log_buffer.log('PreJsons', f'Could not save the catalogue: {exc}')
    return catalog
