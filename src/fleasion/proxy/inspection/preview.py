"""Readable previews of captured HTTP messages, and the reverse trip for edited ones."""

from __future__ import annotations

import asyncio
import json

from fleasion.proxy.http.encoding import decompress_body
from fleasion.proxy.http.reader import read_body, read_head

# Bytes kept per direction for each Proxy tab row
PREVIEW_CAPTURE_CAP = 512 * 1024

# Headers recomputed after an edit, since the typed body is plain and unframed
_FRAMING_HEADERS = frozenset({'content-length', 'transfer-encoding', 'content-encoding'})

# What a Qt text box turns some characters into, applied after line endings
_TEXT_BOX_CHARACTERS = str.maketrans(
    {'\r': '\n', '\u2028': '\n', '\u2029': '\n', '\ufdd0': '\n', '\ufdd1': '\n', '\xa0': ' '}
)


def capture_preview(header: bytes, body: bytes) -> bytes:
    """Join a header block and body, cut at ``PREVIEW_CAPTURE_CAP``."""
    if len(header) >= PREVIEW_CAPTURE_CAP:
        return header[:PREVIEW_CAPTURE_CAP]
    remaining = PREVIEW_CAPTURE_CAP - len(header)
    if len(body) > remaining:
        return b''.join((header, memoryview(body)[:remaining]))
    return header + body


def log_snippet(body: bytes, limit: int = 256) -> str:
    """Return the start of a body on one line, for log messages."""
    if not body:
        return ''
    text = body[:limit].decode('utf-8', errors='replace')
    text = text.replace('\r', '\\r').replace('\n', '\\n')
    return text + '…' if len(body) > limit else text


#
# Captured message to text
#


def _looks_binary(text: str) -> bool:
    if '\x00' in text:
        return True
    sample = text[:2048]
    if not sample:
        return False
    printable = sum(1 for ch in sample if ch in '\t\r\n' or 32 <= ord(ch) < 127 or ord(ch) > 159)
    return printable / len(sample) < 0.85


def _body_text(body: bytes) -> str:
    """Pretty-print JSON, pass other text through, and summarize binary bodies."""
    if not body:
        return ''
    try:
        return json.dumps(json.loads(body), indent=2, ensure_ascii=False)
    except json.JSONDecodeError, UnicodeDecodeError:
        pass

    try:
        text = body.decode('utf-8')
    except UnicodeDecodeError:
        return f'<binary body, {len(body)} bytes>'
    return f'<binary body, {len(body)} bytes>' if _looks_binary(text) else text


async def format_message(raw: bytes) -> str:
    """Render captured wire bytes as the header block plus a decoded, readable body.

    The live proxy's parsers read the capture from memory, so chunked framing
    and compression are handled the same way they were on the wire.
    """
    if not raw:
        return ''
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()

    head = await read_head(reader)
    if head is None:
        return raw.decode('utf-8', errors='replace')
    header_text = head.wire.decode('ascii', errors='replace').rstrip('\r\n')

    # A truncated capture still shows its headers
    try:
        body = await read_body(reader, head.headers)
    except ConnectionError, OSError, RuntimeError, ValueError:
        return header_text + '\r\n'
    body_text = _body_text(decompress_body(body.payload, head.headers))
    if not body_text:
        return header_text + '\r\n'
    return f'{header_text}\r\n\r\n{body_text}'


#
# Edited text to wire bytes
#


def _as_shown(preview: str) -> str:
    """Return the text a Qt text box gives back for an unedited preview."""
    return preview.replace('\r\n', '\n').translate(_TEXT_BOX_CHARACTERS)


def _original_framing(original: bytes) -> tuple[list[bytes], bytes]:
    """Split a message into its framing header lines and its body as framed."""
    head, _, body = original.partition(b'\r\n\r\n')
    lines = [
        line
        for line in head.split(b'\r\n')[1:]
        if line.partition(b':')[0].strip().lower().decode('ascii', 'replace') in _FRAMING_HEADERS
    ]
    return lines, body


def rebuild_edited_message(text: str, original: bytes = b'', preview: str | None = None) -> bytes:
    """Turn a hand-edited preview back into a self-consistent HTTP message.

    Qt text boxes only produce ``\\n`` line endings, so header lines are
    rejoined with CRLF. The edited body is plain text, so any framing and
    encoding headers the user left in are dropped and a fresh Content-Length
    is added, the same way every other rewritten body is sent.

    Parameters
    ----------
    text : str
        The preview as the user left it.
    original : bytes
        The message *preview* was made from.
    preview : str | None
        The preview the user was shown. Parts that still match it are taken
        from *original*, or everything is rebuilt from *text* without it.
    """
    shown = _as_shown(preview) if preview is not None else None
    if text == shown:
        return original
    header_block, _, body_text = text.partition('\n\n')

    # An untouched body keeps its bytes, and with them its framing and encoding
    if shown is not None and body_text == shown.partition('\n\n')[2]:
        framing, body = _original_framing(original)
    else:
        body = body_text.encode('utf-8', errors='replace')
        framing = [b'content-length: ' + str(len(body)).encode()]

    raw_lines = header_block.split('\n')
    first_line = raw_lines[0].strip('\r').encode('utf-8', errors='replace') if raw_lines else b''
    lines = [first_line]
    for raw_line in raw_lines[1:]:
        line = raw_line.strip('\r')
        if not line or ':' not in line:
            continue
        name, _, value = line.partition(':')
        if name.strip().lower() in _FRAMING_HEADERS:
            continue
        lines.append(f'{name.strip()}: {value.strip()}'.encode('utf-8', errors='replace'))

    lines.extend(framing)
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body
