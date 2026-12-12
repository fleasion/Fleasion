"""Helpers for detecting and exporting Roblox document files, read and written by ``libfleasion.rbx``."""

from __future__ import annotations

import gzip

from libfleasion import rbx

RBXM_MAGIC = b'<roblox!\x89\xff\x0d\x0a\x1a\x0a'
"""The bytes that open every binary Roblox document."""

PLACE_ASSET_TYPE = 9
"""The asset type ID of places, which export only as RBXL."""


def get_roblox_document_export_formats(data: bytes, asset_type: int | None = None) -> list[str]:
    """Return converted export formats for a Roblox document payload."""
    kind = rbx.classify(data)
    if asset_type == PLACE_ASSET_TYPE and kind is not None:
        return ['converted_document_rbxl']
    if kind == rbx.DocumentKind.RBXL:
        return ['converted_document_rbxl']
    if kind in {rbx.DocumentKind.RBXM, rbx.DocumentKind.RBXMX}:
        return ['converted_document_rbxm', 'converted_document_rbxmx']
    return []


def get_default_roblox_document_export_format(
    data: bytes, asset_type: int | None = None
) -> str | None:
    """Return the best default converted export format for a Roblox document."""
    kind = rbx.classify(data)
    if asset_type == PLACE_ASSET_TYPE and kind is not None:
        return 'converted_document_rbxl'
    if kind == rbx.DocumentKind.RBXL:
        return 'converted_document_rbxl'
    if kind == rbx.DocumentKind.RBXMX:
        return 'converted_document_rbxmx'
    if kind == rbx.DocumentKind.RBXM:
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
    # A gzipped binary model is passed through as its decompressed bytes
    if data.startswith(b'\x1f\x8b'):
        data = gzip.decompress(data)
    kind = rbx.classify(data)
    if kind is None:
        msg = 'Data is not an RBXM/RBXMX/RBXL document'
        raise ValueError(msg)

    if export_format == 'converted_document_rbxl':
        if kind != rbx.DocumentKind.RBXL and asset_type != PLACE_ASSET_TYPE:
            msg = 'Only DataModel documents can be exported as RBXL'
            raise ValueError(msg)
        return _to_binary_document(data), '.rbxl'

    if export_format == 'converted_document_rbxm':
        if kind == rbx.DocumentKind.RBXL or asset_type == PLACE_ASSET_TYPE:
            msg = 'RBXL documents must be exported as RBXL'
            raise ValueError(msg)
        return _to_binary_document(data), '.rbxm'

    if export_format == 'converted_document_rbxmx':
        if kind == rbx.DocumentKind.RBXL or asset_type == PLACE_ASSET_TYPE:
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
