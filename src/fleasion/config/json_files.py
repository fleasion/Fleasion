"""Reading and atomically writing the JSON files behind settings and configs."""

from __future__ import annotations

import json
import locale
import os
import stat
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from fleasion.utils import log_buffer
from fleasion.utils.formats.json_types import is_json_value

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonObject, JsonValue

    from .types import FileSignature


#
# Encodings
#

_FALLBACK_ENCODINGS: Final = (
    'utf-8-sig',
    'utf-16',
    'utf-16-le',
    'utf-16-be',
    'utf-32',
    'utf-32-le',
    'utf-32-be',
    'cp1252',
)
"""Text encodings older Windows tools saved JSON in, tried after strict UTF-8."""

_SNIFF_BYTES: Final = 8192
"""How much of a file the binary heuristics look at."""

_CONTROL_BYTE_LIMIT: Final = 0x20
"""Bytes below this are control characters."""

_DELETE_BYTE: Final = 0x7F
"""The DEL control character."""

_TEXT_CONTROL_BYTES: Final = frozenset({0x09, 0x0A, 0x0C, 0x0D})
"""Control characters that ordinary text uses: tab, newlines and form feed."""

_BINARY_CONTROL_RATIO: Final = 0.1
"""Share of control bytes above which a file counts as binary."""

_BINARY_REPLACEMENT_RATIO: Final = 0.3
"""Share of undecodable UTF-8 above which a file counts as binary."""


#
# Reading
#


def _parse(raw: bytes | str) -> JsonValue:
    value: object = json.loads(raw)
    if not is_json_value(value):
        msg = 'Decoded value is not valid JSON'
        raise TypeError(msg)
    return value


def _fallback_encodings() -> tuple[str, ...]:
    """The legacy encodings, then the locale's own, without repeats."""
    preferred = locale.getpreferredencoding(do_setlocale=False)
    encodings: dict[str, str] = {}
    for encoding in (*_FALLBACK_ENCODINGS, preferred):
        if encoding:
            encodings.setdefault(encoding.lower(), encoding)
    return tuple(encodings.values())


def decode_json(raw: bytes) -> tuple[JsonValue, bool]:
    """Decode JSON bytes, and report whether it needed a legacy encoding.

    Raises
    ------
    UnicodeDecodeError, json.JSONDecodeError
        The strict UTF-8 error, when no fallback encoding parses either.
    """
    try:
        return _parse(raw), False
    except (UnicodeDecodeError, json.JSONDecodeError) as strict_error:
        error = strict_error

    for encoding in _fallback_encodings():
        try:
            return _parse(raw.decode(encoding)), True
        except LookupError, UnicodeDecodeError, json.JSONDecodeError:
            continue
    raise error


def load_json_file(path: Path) -> JsonValue:
    """Load a JSON file, rewriting it as UTF-8 when it needed a legacy encoding."""
    loaded, recovered = decode_json(path.read_bytes())

    # Future launches then no longer depend on locale-specific decoding
    if recovered:
        with suppress(OSError):
            clear_read_only(path)
            write_json(path, loaded)
    return loaded


#
# Writing
#


def file_signature(path: Path) -> FileSignature:
    """The modification time and size of a file, or ``None`` if it can't be read."""
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def clear_read_only(path: Path) -> None:
    """Make an existing file writable again."""
    with suppress(OSError):
        path.chmod(path.stat().st_mode | stat.S_IWRITE)


def write_json(path: Path, data: JsonValue) -> None:
    """Atomically publish a complete JSON file in its destination directory."""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=path.parent,
            prefix=f'.{path.name}.',
            suffix='.tmp',
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def set_unreadable_file_aside(path: Path, log_category: str) -> bool:
    """Rename a file that couldn't be read, and return whether its path is free to save to.

    Only for a file with damaged contents. One that is locked or denied for now is
    still good, so it stays where it is.
    """
    kept = path.with_name(f'{path.name}.unreadable-{time.time_ns()}')
    try:
        if path.exists():
            path.replace(kept)
            log_buffer.log(log_category, f'Kept unreadable {path.name} as {kept.name}')
    except OSError as exc:
        log_buffer.log(log_category, f'Did not save over unreadable {path.name}: {exc}')
        return False
    return True


#
# Inspecting files to import
#

type ConfigFileStatus = Literal['valid', 'invalid', 'binary', 'unreadable']


@dataclass(frozen=True, slots=True)
class ConfigFileInspection:
    """Result of inspecting a candidate file for import into the configs folder."""

    status: ConfigFileStatus
    data: JsonObject | None = None


def is_config(data: JsonValue) -> bool:
    """Whether decoded JSON has the shape of a config, or of the legacy bare rule list."""
    if isinstance(data, dict):
        return isinstance(data.get('replacement_rules', []), list)
    return isinstance(data, list)


def config_data(data: JsonValue) -> JsonObject:
    """A config object from decoded JSON, accepting the legacy bare rule list."""
    if isinstance(data, dict):
        if isinstance(data.get('replacement_rules', []), list):
            return data
        return {**data, 'replacement_rules': []}
    if isinstance(data, list):
        return {'replacement_rules': data}
    return {'replacement_rules': []}


def inspect_config_file(path: Path) -> ConfigFileInspection:
    """Inspect an external file without changing it or requiring a .json suffix."""
    try:
        raw = path.read_bytes()
    except OSError:
        return ConfigFileInspection('unreadable')

    try:
        loaded, _recovered = decode_json(raw)
    except UnicodeDecodeError, json.JSONDecodeError:
        return ConfigFileInspection('binary' if _is_probably_binary(raw) else 'invalid')

    if not is_config(loaded):
        return ConfigFileInspection('invalid')
    return ConfigFileInspection('valid', config_data(loaded))


def _looks_like_utf16_or_utf32(raw: bytes) -> bool:
    """Whether NUL placement is consistent with a text Unicode encoding."""
    sample = raw[:_SNIFF_BYTES]
    if not sample or b'\x00' not in sample:
        return False
    if sample.startswith((b'\xff\xfe', b'\xfe\xff', b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff')):
        return True

    nul_positions = [index for index, value in enumerate(sample) if value == 0]
    if len(nul_positions) < max(2, len(sample) // 8):
        return False
    even_nuls = sum(index % 2 == 0 for index in nul_positions)
    odd_nuls = len(nul_positions) - even_nuls
    return max(even_nuls, odd_nuls) >= len(nul_positions) * 0.8


def _is_probably_binary(raw: bytes) -> bool:
    """Conservative content heuristics that tell binary from invalid text."""
    if not raw or _looks_like_utf16_or_utf32(raw):
        return False

    sample = raw[:_SNIFF_BYTES]
    if b'\x00' in sample:
        return True
    try:
        sample.decode('utf-8')
    except UnicodeDecodeError:
        pass
    else:
        return False

    replacement_count = sample.decode('utf-8', errors='replace').count('\ufffd')
    control_count = sum(
        (value < _CONTROL_BYTE_LIMIT and value not in _TEXT_CONTROL_BYTES) or value == _DELETE_BYTE
        for value in sample
    )
    return (
        control_count / len(sample) > _BINARY_CONTROL_RATIO
        or replacement_count / len(sample) > _BINARY_REPLACEMENT_RATIO
    )
