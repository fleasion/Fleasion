"""Helpers for detecting and exporting Roblox document files, read and written by ``libfleasion.rbx``."""

from __future__ import annotations

import gzip
from typing import Literal

from libfleasion import rbx

RBXM_MAGIC = b'<roblox!\x89\xff\x0d\x0a\x1a\x0a'
PLACE_ASSET_TYPE = 9

type RobloxDocumentKind = Literal['rbxm', 'rbxmx', 'rbxl']


def decompress_if_needed(data: bytes) -> bytes:
    """Return decompressed document bytes when the cache stored a gzip wrapper."""
    if data.startswith(b'\x1f\x8b'):
        return gzip.decompress(data)
    return data


def classify_roblox_document(data: bytes) -> RobloxDocumentKind | None:
    """Classify bytes as rbxm, rbxmx, rbxl, or not a Roblox document."""
    return rbx.classify(data)


def get_roblox_document_export_formats(data: bytes, asset_type: int | None = None) -> list[str]:
    """Return converted export formats for a Roblox document payload."""
    kind = classify_roblox_document(data)
    if asset_type == PLACE_ASSET_TYPE and kind in {'rbxl', 'rbxm', 'rbxmx'}:
        return ['converted_document_rbxl']
    if kind == 'rbxl':
        return ['converted_document_rbxl']
    if kind in {'rbxm', 'rbxmx'}:
        return ['converted_document_rbxm', 'converted_document_rbxmx']
    return []


def get_default_roblox_document_export_format(
    data: bytes, asset_type: int | None = None
) -> str | None:
    """Return the best default converted export format for a Roblox document."""
    kind = classify_roblox_document(data)
    if asset_type == PLACE_ASSET_TYPE and kind in {'rbxl', 'rbxm', 'rbxmx'}:
        return 'converted_document_rbxl'
    if kind == 'rbxl':
        return 'converted_document_rbxl'
    if kind == 'rbxmx':
        return 'converted_document_rbxmx'
    if kind == 'rbxm':
        return 'converted_document_rbxm'
    return None


def export_roblox_document(
    data: bytes,
    export_format: str,
    asset_type: int | None = None,
) -> tuple[bytes, str]:
    """Convert a Roblox document payload to the requested export format.

    Raises
    ------
    ValueError
        If the data is not a Roblox document, the format does not suit it, or
        it cannot be converted.
    """
    data = decompress_if_needed(data)
    kind = classify_roblox_document(data)
    if kind is None:
        msg = 'Data is not an RBXM/RBXMX/RBXL document'
        raise ValueError(msg)

    if export_format == 'converted_document_rbxl':
        if kind != 'rbxl' and asset_type != PLACE_ASSET_TYPE:
            msg = 'Only DataModel documents can be exported as RBXL'
            raise ValueError(msg)
        return _to_binary_document(data), '.rbxl'

    if export_format == 'converted_document_rbxm':
        if kind == 'rbxl' or asset_type == PLACE_ASSET_TYPE:
            msg = 'RBXL documents must be exported as RBXL'
            raise ValueError(msg)
        return _to_binary_document(data), '.rbxm'

    if export_format == 'converted_document_rbxmx':
        if kind == 'rbxl' or asset_type == PLACE_ASSET_TYPE:
            msg = 'RBXL documents must be exported as RBXL'
            raise ValueError(msg)
        if not data.startswith(RBXM_MAGIC):
            return data, '.rbxmx'
        return rbx.Document.read(data).to_rbxmx(), '.rbxmx'

    msg = f'Unsupported Roblox document export format: {export_format}'
    raise ValueError(msg)


def _to_binary_document(data: bytes) -> bytes:
    if data.startswith(RBXM_MAGIC):
        return data
    return rbx.Document.read(data).to_rbxm()
