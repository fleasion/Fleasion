"""Hosts file entries that point Roblox hosts at the proxy.

Entries carry a marker comment so they can be found and removed again, even
after a crash. On Windows a reboot-time rename restores a clean copy if the
proxy never got the chance.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, TypedDict, TypeIs
lazy import winreg  # pyright: ignore[reportMissingModuleSource]

from fleasion.proxy.roblox_hosts import INTERCEPT_HOSTS
from fleasion.proxy.types import ProxyStartError
from fleasion.utils import log_buffer
from fleasion.utils.formats.json_types import as_object_list
from fleasion.utils.macos import proxy_helper as macos_proxy_helper

from . import dns, host_os

if TYPE_CHECKING:
    from collections.abc import Iterable
    from typing import BinaryIO


class _HostsEntry(TypedDict):
    ip: str
    line_no: int
    line: str


class _BinaryLineFile(Protocol):
    def seek(self, offset: int, whence: int = 0, /) -> int: ...

    def read(self, size: int = -1, /) -> bytes: ...


def _is_str_list(value: object) -> TypeIs[list[str]]:
    values = as_object_list(value)
    return values is not None and all(isinstance(item, str) for item in values)


HOSTS_FILE: Path = (
    Path('/etc/hosts')
    if host_os.IS_MACOS or host_os.IS_LINUX
    else Path(os.environ.get(host_os.SYSTEM_ROOT_ENV_KEY, r'C:\Windows'))
    / 'System32'
    / 'drivers'
    / 'etc'
    / 'hosts'
)
_HOSTS_MARKER = '# Fleasion proxy entry'
_HOSTS_FILE_REPAIR_THRESHOLD_BYTES = 512 * 1024
_SEARCH_BLOCK_BYTES: Final = 1024 * 1024

# Registry key used by Windows to replace files on next reboot
_PENDING_RENAME_KEY = r'SYSTEM\CurrentControlSet\Control\Session Manager'
_PENDING_RENAME_VALUE = 'PendingFileRenameOperations'

REBOOT_HOSTS_COPY_NAME = 'fleasion_hosts_restore.txt'
"""The clean copy that replaces the hosts file on the next boot after a crash."""


def _reboot_hosts_copy() -> Path:
    """Keep the copy beside the hosts file.

    A boot-time rename cannot cross drives, and it keeps the copy's permissions,
    so the copy has to get them from the same folder.
    """
    return HOSTS_FILE.with_name(REBOOT_HOSTS_COPY_NAME)


def _hosts_newline() -> str | None:
    """Keep line endings as they are, except on Windows, where new entries need its own."""
    return None if host_os.IS_WINDOWS else ''


def _read_hosts_text() -> str:
    """Read the hosts file so that writing it back restores bytes that are not UTF-8."""
    return HOSTS_FILE.read_text(
        encoding='utf-8', errors='surrogateescape', newline=_hosts_newline()
    )


#
# Reboot cleanup
#


def _nt_path(p: Path) -> str:
    """Return the NT namespace path required by PendingFileRenameOperations."""
    return f'\\??\\{p}'


def _pending_rename_entries(key: winreg.HKEYType) -> list[str] | None:
    try:
        existing, value_type = winreg.QueryValueEx(key, _PENDING_RENAME_VALUE)
    except FileNotFoundError:
        return None
    if value_type != winreg.REG_MULTI_SZ or not _is_str_list(existing):
        return None
    return list(existing)


def _without_pending_rename_source(entries: list[str], source: str) -> list[str]:
    filtered: list[str] = []
    index = 0
    while index < len(entries):
        if index + 1 < len(entries):
            if entries[index].lower() == source.lower():
                index += 2
                continue
            filtered.extend((entries[index], entries[index + 1]))
            index += 2
        else:
            filtered.append(entries[index])
            index += 1
    return filtered


def _schedule_pending_hosts_rename(source: str, destination: str) -> None:
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        _PENDING_RENAME_KEY,
        access=winreg.KEY_ALL_ACCESS,
    ) as key:
        entries = _pending_rename_entries(key) or []
        filtered = _without_pending_rename_source(entries, source)
        filtered.extend((source, destination))
        winreg.SetValueEx(key, _PENDING_RENAME_VALUE, 0, winreg.REG_MULTI_SZ, filtered)


def _cancel_pending_hosts_rename(source: str) -> bool:
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        _PENDING_RENAME_KEY,
        access=winreg.KEY_ALL_ACCESS,
    ) as key:
        entries = _pending_rename_entries(key)
        if entries is None:
            return False
        filtered = _without_pending_rename_source(entries, source)
        if filtered:
            winreg.SetValueEx(key, _PENDING_RENAME_VALUE, 0, winreg.REG_MULTI_SZ, filtered)
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, _PENDING_RENAME_VALUE)
    return True


def _write_reboot_cleanup_hosts_copy() -> None:
    clean_content = ''.join(
        line
        for line in _read_hosts_text().splitlines(keepends=True)
        if _HOSTS_MARKER not in line
        and not _hosts_line_has_target_loopback(line, set(INTERCEPT_HOSTS))
    )
    with _reboot_hosts_copy().open('w', encoding='utf-8', errors='surrogateescape') as copy:
        copy.write(clean_content)

        # The rename outlives a power cut, so the content has to as well
        copy.flush()
        os.fsync(copy.fileno())


def schedule_hosts_cleanup_on_reboot() -> None:
    """Register a PendingFileRenameOperations hosts cleanup for the next Windows boot."""
    if not host_os.IS_WINDOWS:
        return
    if hosts_file_is_oversized():
        log_buffer.log(
            'Hosts',
            'Skipped reboot hosts cleanup because the hosts file is too large to read safely',
        )
        return
    try:
        _write_reboot_cleanup_hosts_copy()
        # The mark lets the rename replace a file that already exists
        _schedule_pending_hosts_rename(_nt_path(_reboot_hosts_copy()), f'!{_nt_path(HOSTS_FILE)}')
        log_buffer.log('Hosts', 'Crash guard: hosts cleanup scheduled for next reboot')
    except (OSError, TypeError, ValueError) as exc:
        # A rename left from an earlier crash must not install a partial copy
        with contextlib.suppress(OSError):
            _reboot_hosts_copy().unlink(missing_ok=True)
        log_buffer.log('Hosts', f'Could not schedule reboot cleanup (non-fatal): {exc}')


def cancel_hosts_cleanup_on_reboot() -> None:
    """Remove the PendingFileRenameOperations hosts cleanup after a clean exit."""
    if not host_os.IS_WINDOWS:
        return
    try:
        if not _cancel_pending_hosts_rename(_nt_path(_reboot_hosts_copy())):
            return
        with contextlib.suppress(OSError):
            _reboot_hosts_copy().unlink(missing_ok=True)
        log_buffer.log('Hosts', 'Crash guard: reboot cleanup cancelled (clean exit)')
    except (OSError, TypeError, ValueError) as exc:
        log_buffer.log('Hosts', f'Could not cancel reboot cleanup (non-fatal): {exc}')


#
# Entry layout
#


_HOSTS_WRITE_RETRIES = 8
_HOSTS_WRITE_DELAY = 0.25  # seconds between direct-write retries
_HOSTS_IPV4_LOOPBACK = '127.0.0.1'
_HOSTS_IPV6_LOOPBACK = '::1'
_HOSTS_LOOPBACK_IPS = frozenset({_HOSTS_IPV4_LOOPBACK, _HOSTS_IPV6_LOOPBACK})
_HOSTS_ACTIVE_LOOPBACK_IPS: tuple[str, ...] | None = None

# Voidstrap has been observed leaving stale Roblox edge-IP mappings tagged with
# this marker.  They prevent our loopback proxy from owning the same hostnames.
# Keep this deliberately narrow: only lines with this exact marker *and* one
# of the hostnames we are about to intercept are eligible for cleanup.
_VOIDSTRAP_GU_ACC_MARKER = '#gu_acc'


def _required_hosts_loopbacks() -> tuple[str, ...]:
    """Return loopback mappings Fleasion should own in the hosts file."""
    if _HOSTS_ACTIVE_LOOPBACK_IPS:
        return _HOSTS_ACTIVE_LOOPBACK_IPS
    if host_os.IS_WINDOWS:
        return (_HOSTS_IPV4_LOOPBACK, _HOSTS_IPV6_LOOPBACK)
    return (_HOSTS_IPV4_LOOPBACK,)


def set_active_hosts_loopbacks(
    loopbacks: tuple[str, ...] | list[str] | set[str] | None,
) -> None:
    if not loopbacks:
        globals()['_HOSTS_ACTIVE_LOOPBACK_IPS'] = None
        return
    ordered: list[str] = [
        ip for ip in (_HOSTS_IPV4_LOOPBACK, _HOSTS_IPV6_LOOPBACK) if ip in loopbacks
    ]
    globals()['_HOSTS_ACTIVE_LOOPBACK_IPS'] = tuple(ordered) or None


def _is_hosts_loopback_ip(ip: str) -> bool:
    return str(ip or '').strip().lower() in _HOSTS_LOOPBACK_IPS


#
# Reading
#


def _parse_active_hosts_entries(content: str) -> dict[str, list[_HostsEntry]]:
    """Parse active hosts-file mappings keyed by lowercase hostname."""
    entries: dict[str, list[_HostsEntry]] = {}
    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        active = raw_line.split('#', 1)[0].strip()
        if not active:
            continue
        parts = active.split()
        if len(parts) < 2:
            continue
        ip = parts[0]
        for hostname in parts[1:]:
            host_key = hostname.strip().lower()
            if not host_key:
                continue
            entries.setdefault(host_key, []).append(
                {
                    'ip': ip,
                    'line_no': line_no,
                    'line': raw_line.rstrip('\r\n'),
                }
            )
    return entries


def _hosts_conflicts(
    hosts: set[str], entries: dict[str, list[_HostsEntry]]
) -> list[tuple[str, _HostsEntry]]:
    conflicts: list[tuple[str, _HostsEntry]] = []
    for host in sorted(hosts):
        conflicts.extend(
            (host, entry)
            for entry in entries.get(host.lower(), [])
            if not _is_hosts_loopback_ip(entry.get('ip', ''))
        )
    return conflicts


#
# Errors and size
#


def _record_hosts_error(error_details: host_os.ErrorDetails | None, exc_or_text: object) -> None:
    if error_details is None:
        return
    err_text = str(exc_or_text)
    all_attempts_exhausted = 'all strategies exhausted' in err_text.lower()
    error_details.clear()
    error_details.update(
        {
            'hosts_path': str(HOSTS_FILE),
            'hosts_directory': str(HOSTS_FILE.parent),
            'error': err_text,
            'all_attempts_exhausted': all_attempts_exhausted,
            'notify_user': isinstance(exc_or_text, PermissionError) or all_attempts_exhausted,
        }
    )


def hosts_file_size() -> int | None:
    """Return the system hosts-file size without opening or reading it."""
    try:
        return HOSTS_FILE.stat().st_size
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def _record_oversized_hosts_error(error_details: host_os.ErrorDetails | None, size: int) -> None:
    if error_details is None:
        return
    error_details.clear()
    error_details.update(
        {
            'error_code': ProxyStartError.HOSTS_FILE_TOO_LARGE,
            'hosts_path': str(HOSTS_FILE),
            'hosts_directory': str(HOSTS_FILE.parent),
            'hosts_size_bytes': size,
            'hosts_size_limit_bytes': _HOSTS_FILE_REPAIR_THRESHOLD_BYTES,
            'error': (
                f'Hosts file is {size} bytes; Fleasion will not read files larger than '
                f'{_HOSTS_FILE_REPAIR_THRESHOLD_BYTES} bytes without repair.'
            ),
            'notify_user': True,
        }
    )


def hosts_file_is_oversized(error_details: host_os.ErrorDetails | None = None) -> bool:
    """Return whether the hosts file is too large for whole-file operations."""
    size = hosts_file_size()
    if size is None or size <= _HOSTS_FILE_REPAIR_THRESHOLD_BYTES:
        return False
    _record_oversized_hosts_error(error_details, size)
    return True


def _log_hosts_conflicts(conflicts: list[tuple[str, _HostsEntry]]) -> None:
    for host, entry in conflicts:
        # The log is UTF-8, but the line may hold bytes that are not
        line = entry['line'].encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')
        log_buffer.log('Hosts', f'Hosts conflict for {host}: line {entry["line_no"]}: {line}')


def verify_hosts_entries(
    hosts: set[str], error_details: host_os.ErrorDetails | None = None
) -> bool:
    """Verify exact active hosts mappings after a write and DNS flush."""
    if hosts_file_is_oversized(error_details):
        return False
    try:
        existing = HOSTS_FILE.read_text(encoding='utf-8', errors='replace')
    except OSError as exc:
        log_buffer.log('Hosts', f'Hosts verification failed: cannot read hosts file: {exc}')
        _record_hosts_error(error_details, exc)
        return False

    entries = _parse_active_hosts_entries(existing)
    conflicts = _hosts_conflicts(hosts, entries)
    if conflicts:
        _log_hosts_conflicts(conflicts)
        _record_hosts_error(error_details, 'active conflicting hosts mappings detected')
        return False

    missing: list[str] = []
    required_ips = _required_hosts_loopbacks()
    for host in sorted(hosts):
        host_entries = entries.get(host.lower(), [])
        missing.extend(
            f'{host}->{ip}'
            for ip in required_ips
            if not any(str(entry.get('ip', '')).lower() == ip for entry in host_entries)
        )

    if missing:
        log_buffer.log(
            'Hosts',
            f'Hosts verification failed: missing active mappings for {", ".join(missing)}',
        )
        _record_hosts_error(
            error_details, f'missing active hosts mappings for {", ".join(missing)}'
        )
        return False

    log_buffer.log('Hosts', f'Hosts verification passed for: {", ".join(sorted(hosts))}')
    return True


def _hosts_line_has_target_loopback(raw_line: str, hosts: set[str]) -> bool:
    active = raw_line.split('#', 1)[0].strip()
    if not active:
        return False
    parts = active.split()
    if len(parts) < 2 or not _is_hosts_loopback_ip(parts[0]):
        return False
    target_hosts = {host.lower() for host in hosts}
    return any(host.lower() in target_hosts for host in parts[1:])


def _has_own_line(data: bytes, hosts: set[str], needles: Iterable[bytes]) -> bool:
    # Most blocks of a long block list mention nothing of interest, which is quick to see
    lowered = data.lower()
    if not any(needle in lowered for needle in needles):
        return False
    return any(
        _HOSTS_MARKER in line or _hosts_line_has_target_loopback(line, hosts)
        for line in data.decode('utf-8', errors='replace').splitlines()
    )


def _shorten_unfinished_line(line: bytes) -> bytes:
    """Keep only what the rest of a very long line still has to be read with."""
    if b'#' in line:
        return b'#' + line[-len(_HOSTS_MARKER) :]
    if not line.strip():
        return b''
    address, last_word = line.split(None, 1)[0], line.rsplit(None, 1)[-1]
    return address[:256] + b' ' + last_word[-256:]


def _search_own_lines(source: BinaryIO, hosts: set[str]) -> bool:
    """Look for Fleasion's lines block by block, since a damaged file can be huge."""
    needles = [text.lower().encode() for text in (_HOSTS_MARKER, *hosts)]
    unfinished = b''
    while block := source.read(_SEARCH_BLOCK_BYTES):
        lines, _, unfinished = (unfinished + block).rpartition(b'\n')
        if _has_own_line(lines, hosts, needles):
            return True

        if len(unfinished) > _SEARCH_BLOCK_BYTES:
            if _has_own_line(unfinished, hosts, needles):
                return True
            unfinished = _shorten_unfinished_line(unfinished)
    return _has_own_line(unfinished, hosts, needles)


def has_stale_hosts_entries(hosts: set[str] | None = None) -> bool:
    """Return whether Fleasion-owned hosts entries need privileged cleanup.

    Works for a file of any size. Raises ``OSError`` if the file cannot be read,
    since it may still hold entries then.
    """
    try:
        with HOSTS_FILE.open('rb') as source:
            return _search_own_lines(source, set(hosts or INTERCEPT_HOSTS))
    except FileNotFoundError:
        return False


def hosts_file_loopback_hosts(hosts: set[str]) -> set[str]:
    """Return requested hosts that already have active loopback mappings."""
    if hosts_file_is_oversized():
        return set()
    try:
        existing = HOSTS_FILE.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return set()
    entries = _parse_active_hosts_entries(existing)
    present: set[str] = set()
    for host in sorted(hosts):
        if any(
            _is_hosts_loopback_ip(entry.get('ip', '')) for entry in entries.get(host.lower(), [])
        ):
            present.add(host)
    return present


#
# Repair
#


def _is_voidstrap_gu_acc_line(raw_line: str, hosts: set[str]) -> bool:
    """Return whether *raw_line* is a known stale Voidstrap hosts entry.

    Some affected files prefix an existing line with ``#gu_acc`` while other
    lines end in that marker.  Matching host tokens, rather than attempting to
    parse the line as an active mapping, handles both forms without touching
    unrelated ``#gu_acc`` content.
    """
    if _VOIDSTRAP_GU_ACC_MARKER not in raw_line.lower():
        return False
    target_hosts = {host.lower() for host in hosts}
    return any(token.lower() in target_hosts for token in raw_line.split())


def _remove_voidstrap_gu_acc_entries(
    hosts: set[str], error_details: host_os.ErrorDetails | None = None
) -> bool:
    """Remove known Voidstrap ``#gu_acc`` entries for Fleasion proxy hosts."""
    if hosts_file_is_oversized(error_details):
        return False
    try:
        existing = _read_hosts_text()
    except FileNotFoundError:
        return True
    except OSError as exc:
        _record_hosts_error(error_details, exc)
        log_buffer.log('Hosts', f'Cannot read hosts file for Voidstrap cleanup: {exc}')
        return False

    lines = existing.splitlines(keepends=True)
    filtered = [line for line in lines if not _is_voidstrap_gu_acc_line(line, hosts)]
    removed_count = len(lines) - len(filtered)
    if not removed_count:
        return True

    try:
        _write_hosts_file(''.join(filtered))
    except OSError as exc:
        _record_hosts_error(error_details, exc)
        log_buffer.log('Hosts', f'Failed to remove Voidstrap #gu_acc entries: {exc}')
        return False

    log_buffer.log(
        'Hosts',
        f'Removed {removed_count} stale Voidstrap #gu_acc hosts entr'
        f'{"y" if removed_count == 1 else "ies"}',
    )
    return True


def _spilled_hosts_line_should_remove(line_file: _BinaryLineFile, hosts: set[str]) -> bool:
    """Classify an unterminated hosts line without loading it into memory."""
    line_file.seek(0)
    prefix = line_file.read(4096)
    first_token = prefix.lstrip(b' \t\r\n').split(None, 1)[0].lower() if prefix.strip() else b''
    is_loopback = first_token in {b'127.0.0.1', b'::1'}

    target_patterns = [
        re.compile(rb'(?<!\S)' + re.escape(host.encode('ascii')) + rb'(?!\S)', re.IGNORECASE)
        for host in hosts
    ]
    marker = _HOSTS_MARKER.encode('ascii')
    voidstrap_marker = _VOIDSTRAP_GU_ACC_MARKER.encode('ascii')
    marker_tail = b''
    voidstrap_tail = b''
    target_tail = b''
    active_tail = b''
    marker_found = False
    voidstrap_marker_found = False
    target_found = False
    active_target_found = False
    active_done = False
    max_target_len = max((len(host.encode('ascii')) for host in hosts), default=1)

    line_file.seek(0)
    while chunk := line_file.read(64 * 1024):
        marker_scan = marker_tail + chunk
        if marker in marker_scan:
            marker_found = True
        marker_tail = marker_scan[-(len(marker) - 1) :]

        voidstrap_scan = voidstrap_tail + chunk.lower()
        if voidstrap_marker in voidstrap_scan:
            voidstrap_marker_found = True
        voidstrap_tail = voidstrap_scan[-(len(voidstrap_marker) - 1) :]

        target_scan = target_tail + chunk
        if any(pattern.search(target_scan) for pattern in target_patterns):
            target_found = True
        target_tail = target_scan[-(max_target_len + 1) :]

        if is_loopback and not active_done:
            active_scan = active_tail + chunk
            comment_start = active_scan.find(b'#')
            if comment_start >= 0:
                active_scan = active_scan[:comment_start]
                active_done = True
            if any(pattern.search(active_scan) for pattern in target_patterns):
                active_target_found = True
            if not active_done:
                active_tail = active_scan[-(max_target_len + 1) :]

    return (
        marker_found
        or (is_loopback and active_target_found)
        or (voidstrap_marker_found and target_found)
    )


def _repair_hosts_file_with_temp(
    fd: int,
    temp_path: Path,
    target_hosts: set[str],
    error_details: host_os.ErrorDetails | None,
    *,
    require_safe_size: bool,
) -> bool:
    original_mode: int | None = None
    removed_blank_lines = 0
    removed_proxy_lines = 0
    output_size = 0
    try:
        original_mode = stat.S_IMODE(HOSTS_FILE.stat().st_mode)
    except OSError as exc:
        _record_hosts_error(error_details, exc)
        return False
    with (
        HOSTS_FILE.open('rb') as source,
        os.fdopen(fd, 'wb') as target,
        contextlib.ExitStack() as spill_stack,
    ):
        # Process blocks so a file containing billions of blank lines does
        # not turn into billions of Python loop iterations. Only the
        # incomplete final line of each block is carried forward. If that
        # line has no terminator, it is spilled to disk rather than
        # accumulated in memory.
        pending = b''
        pending_spill = None
        stop_after_oversized = False

        def _write_repair_line(raw_line: bytes) -> None:
            nonlocal removed_blank_lines, removed_proxy_lines, stop_after_oversized
            if not raw_line.strip(b' \t\r\n'):
                removed_blank_lines += 1
                return
            line = raw_line.decode('utf-8', errors='replace')
            if (
                _HOSTS_MARKER in line
                or _hosts_line_has_target_loopback(line, target_hosts)
                or _is_voidstrap_gu_acc_line(line, target_hosts)
            ):
                removed_proxy_lines += 1
                return
            target.write(raw_line)
            if require_safe_size and target.tell() > _HOSTS_FILE_REPAIR_THRESHOLD_BYTES:
                stop_after_oversized = True

        def _process_complete_block(data: bytes) -> bytes:
            nonlocal removed_blank_lines
            if b'\n' not in data:
                return data
            last_newline = data.rfind(b'\n')
            complete, remainder = data[: last_newline + 1], data[last_newline + 1 :]
            complete, blank_count = re.subn(rb'(?m)^[ \t]*(?:\r\n|\n|\r)', b'', complete)
            removed_blank_lines += blank_count
            for raw_line in complete.splitlines(keepends=True):
                _write_repair_line(raw_line)
                if stop_after_oversized:
                    break
            return remainder

        while not stop_after_oversized and (chunk := source.read(1024 * 1024)):
            if pending_spill is not None:
                newline = chunk.find(b'\n')
                if newline < 0:
                    pending_spill.write(chunk)
                    continue
                pending_spill.write(chunk[: newline + 1])
                pending_spill.flush()
                if _spilled_hosts_line_should_remove(pending_spill, target_hosts):
                    removed_proxy_lines += 1
                else:
                    pending_spill.seek(0)
                    shutil.copyfileobj(pending_spill, target, length=64 * 1024)
                    if require_safe_size and target.tell() > _HOSTS_FILE_REPAIR_THRESHOLD_BYTES:
                        stop_after_oversized = True
                pending_spill.close()
                pending_spill = None
                pending = b''
                if stop_after_oversized:
                    break
                chunk = chunk[newline + 1 :]
                if not chunk:
                    continue

            if pending:
                newline = chunk.find(b'\n')
                if newline < 0:
                    if len(pending) + len(chunk) <= 1024 * 1024:
                        pending += chunk
                    else:
                        pending_spill = spill_stack.enter_context(
                            tempfile.TemporaryFile(mode='w+b')
                        )
                        pending_spill.write(pending)
                        pending_spill.write(chunk)
                        pending = b''
                    continue
                _write_repair_line(pending + chunk[: newline + 1])
                pending = b''
                if stop_after_oversized:
                    break
                chunk = chunk[newline + 1 :]
                if not chunk:
                    continue

            if b'\n' in chunk:
                pending = _process_complete_block(chunk)
            elif chunk.strip(b' \t\r'):
                pending = chunk
            else:
                removed_blank_lines += 1

        if not stop_after_oversized:
            if pending_spill is not None:
                pending_spill.flush()
                if _spilled_hosts_line_should_remove(pending_spill, target_hosts):
                    removed_proxy_lines += 1
                else:
                    pending_spill.seek(0)
                    shutil.copyfileobj(pending_spill, target, length=64 * 1024)
                pending_spill.close()
                pending_spill = None
            elif pending:
                _write_repair_line(pending)
        if pending_spill is not None:
            pending_spill.close()
        output_size = target.tell()

    output_is_oversized = output_size > _HOSTS_FILE_REPAIR_THRESHOLD_BYTES
    if output_is_oversized and require_safe_size:
        _record_oversized_hosts_error(error_details, output_size)
        if error_details is not None:
            error_details.update(
                {
                    'error_code': ProxyStartError.HOSTS_FILE_REPAIR_FAILED,
                    'repair_attempted': True,
                    'repair_output_size_bytes': output_size,
                }
            )
        return False

    Path(temp_path).chmod(original_mode)

    timestamp = datetime.now(UTC).astimezone().strftime('%Y%m%d-%H%M%S')
    backup_path = HOSTS_FILE.with_name(f'{HOSTS_FILE.name}.fleasion-backup-{timestamp}')
    suffix = 1
    while backup_path.exists():
        backup_path = HOSTS_FILE.with_name(
            f'{HOSTS_FILE.name}.fleasion-backup-{timestamp}-{suffix}'
        )
        suffix += 1

    Path(HOSTS_FILE).replace(backup_path)
    try:
        Path(temp_path).replace(HOSTS_FILE)
    except Exception:
        Path(backup_path).replace(HOSTS_FILE)
        raise

    repaired_size = hosts_file_size()
    if repaired_size is None or (
        require_safe_size and repaired_size > _HOSTS_FILE_REPAIR_THRESHOLD_BYTES
    ):
        if error_details is not None:
            error_details.update(
                {
                    'error_code': ProxyStartError.HOSTS_FILE_REPAIR_FAILED,
                    'repair_attempted': True,
                    'repair_output_size_bytes': repaired_size,
                }
            )
        return False
    backup_deleted = False
    try:
        backup_path.unlink(missing_ok=True)
        backup_deleted = True
    except OSError as exc:
        # The repaired hosts file is already valid; a backup-delete
        # failure must not roll back a successful repair. Keep the issue
        # visible in the log so it can be cleaned up later.
        log_buffer.log('Hosts', f'Could not remove temporary repair backup: {exc}')
    if error_details is not None:
        error_details.clear()
        error_details.update(
            {
                'repair_attempted': True,
                'repair_succeeded': True,
                'backup_path': str(backup_path),
                'backup_deleted': backup_deleted,
                'hosts_path': str(HOSTS_FILE),
                'hosts_size_bytes': repaired_size,
                'repair_output_oversized': repaired_size > _HOSTS_FILE_REPAIR_THRESHOLD_BYTES,
                'removed_blank_lines': removed_blank_lines,
                'removed_proxy_lines': removed_proxy_lines,
            }
        )
    log_buffer.log(
        'Hosts',
        f'Repaired hosts file: removed {removed_blank_lines} blank lines and '
        f'{removed_proxy_lines} Fleasion-owned lines; temporary backup deleted={backup_deleted}',
    )
    return True


def repair_hosts_file(
    hosts: set[str] | None = None,
    error_details: host_os.ErrorDetails | None = None,
    *,
    require_safe_size: bool = True,
) -> bool:
    """Stream-repair an oversized hosts file without loading it into memory.

    Blank lines and Fleasion-owned/stale mappings are removed. Every other
    non-empty line is copied byte-for-byte so user and VM mappings remain
    intact. The original file is renamed to a timestamped backup before the
    repaired file is atomically installed.
    """
    target_hosts = set(hosts or INTERCEPT_HOSTS)
    size = hosts_file_size()
    if size is None or size == 0:
        if size is None:
            _record_hosts_error(error_details, 'Could not stat the hosts file before repair.')
        return size == 0

    temp_path: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(
            dir=HOSTS_FILE.parent,
            prefix='.fleasion_hosts_repair_',
        )
        temp_path = Path(temp_name)
        return _repair_hosts_file_with_temp(
            fd,
            temp_path,
            target_hosts,
            error_details,
            require_safe_size=require_safe_size,
        )
    except OSError as exc:
        _record_hosts_error(error_details, exc)
        if error_details is not None:
            error_details.update(
                {'error_code': ProxyStartError.HOSTS_FILE_REPAIR_FAILED, 'repair_attempted': True}
            )
        return False
    finally:
        if temp_path is not None:
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)


#
# Writing
#


def _atomic_replace_hosts_file(content: str) -> None:
    fd, raw_tmp_path = tempfile.mkstemp(dir=HOSTS_FILE.parent, prefix='.fleasion_hosts_')
    tmp_path = Path(raw_tmp_path)
    try:
        with os.fdopen(
            fd, 'w', encoding='utf-8', errors='surrogateescape', newline=_hosts_newline()
        ) as handle:
            handle.write(content)
        # Temporary files are private, but every program has to read this one
        tmp_path.chmod(stat.S_IMODE(HOSTS_FILE.stat().st_mode) if HOSTS_FILE.exists() else 0o644)
        tmp_path.replace(HOSTS_FILE)
        log_buffer.log(
            'Hosts',
            'Hosts file updated via atomic rename (security software workaround)',
        )
    except OSError:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _overwrite_hosts_file(content: str) -> None:
    original = HOSTS_FILE.read_bytes() if HOSTS_FILE.exists() else b''
    try:
        HOSTS_FILE.write_text(
            content, encoding='utf-8', errors='surrogateescape', newline=_hosts_newline()
        )
    except OSError:
        # Writing empties the file first, so a full disk would cut it short
        with contextlib.suppress(OSError):
            HOSTS_FILE.write_bytes(original)
        raise


def _write_hosts_file(content: str) -> None:
    """Write *content* to the system hosts file, working around security
    software (e.g. Webroot SecureAnywhere / WRSVC) that intermittently or
    persistently locks the hosts file against direct writes.

    Strategy (applied in order):
      0. If the hosts file has the read-only attribute set, clear it first.
      1. Retry direct write up to *_HOSTS_WRITE_RETRIES* times with a short
         delay.  This handles brief/scan-time locks held by AV drivers.
      2. Write to a temporary file in the same directory, then use
         ``os.replace()`` (an atomic rename).  Rename is a directory-entry
         operation that bypasses file-content write filters used by some
         security products.

    Raises ``OSError`` if both strategies are exhausted.
    """
    HOSTS_FILE.parent.mkdir(exist_ok=True)

    # --- Strategy 0: clear read-only attribute if present ---
    if HOSTS_FILE.exists():
        current_mode = HOSTS_FILE.stat().st_mode
        if not (current_mode & stat.S_IWRITE):
            try:
                HOSTS_FILE.chmod(current_mode | stat.S_IWRITE)
                log_buffer.log('Hosts', 'Hosts file was read-only — cleared read-only attribute')
            except OSError as exc:
                log_buffer.log('Hosts', f'Failed to clear read-only attribute on hosts file: {exc}')

    last_exc: OSError | None = None

    # --- Strategy 1: direct write with retries ---
    for attempt in range(_HOSTS_WRITE_RETRIES):
        try:
            _overwrite_hosts_file(content)
        except PermissionError as exc:
            last_exc = exc
            if attempt < _HOSTS_WRITE_RETRIES - 1:
                log_buffer.log(
                    'Hosts',
                    f'Hosts write blocked (attempt {attempt + 1}/{_HOSTS_WRITE_RETRIES}), '
                    f'retrying in {_HOSTS_WRITE_DELAY * 1000:.0f} ms '
                    f'(security software may be holding a lock)…',
                )
                time.sleep(_HOSTS_WRITE_DELAY)
        except OSError:
            raise  # non-permission errors are not retryable
        else:
            return

    # --- Strategy 2: temp-file + atomic rename ---
    log_buffer.log(
        'Hosts',
        f'Direct write failed after {_HOSTS_WRITE_RETRIES} attempts — '
        'attempting atomic rename workaround for security software lock…',
    )
    try:
        _atomic_replace_hosts_file(content)
    except OSError as exc:
        msg = (
            f'Cannot write hosts file — all strategies exhausted. '
            f'If Webroot, Kaspersky, or another security product is installed, open its settings '
            f'and try to disable any setting relating to protecting the hosts file. '
            f'Last direct-write error: {last_exc}; rename error: {exc}'
        )
        raise PermissionError(msg) from exc


#
# Adding and removing entries
#


def _add_hosts_entries_with_macos_helper(
    hosts: set[str],
    error_details: host_os.ErrorDetails | None,
) -> bool:
    if not macos_proxy_helper.helper_apply_hosts(set(hosts)):
        _record_hosts_error(error_details, 'macOS proxy helper failed to apply hosts entries')
        return False
    for host in sorted(hosts):
        log_buffer.log('Hosts', f'Added redirect through macOS helper: {host} -> 127.0.0.1')
    return True


def _read_hosts_file_for_add(error_details: host_os.ErrorDetails | None) -> str | None:
    try:
        return _read_hosts_text()
    except FileNotFoundError:
        existing = (
            '# Copyright (c) 1993-2009 Microsoft Corp.\n'
            '#\n'
            '# This is a sample HOSTS file used by Microsoft TCP/IP for Windows.\n'
            '#\n'
            '# This file contains the mappings of IP addresses to host names. Each\n'
            '# entry should be kept on an individual line. The IP address should\n'
            '# be placed in the first column followed by the corresponding host name.\n'
            '# The IP address and the host name should be separated by at least one\n'
            '# space.\n'
            '#\n'
            '# Additionally, comments (such as these) may be inserted on individual\n'
            "# lines or following the machine name denoted by a '#' symbol.\n"
            '#\n'
            '# For example:\n'
            '#\n'
            '#      102.54.94.97     rhino.acme.com          # source server\n'
            '#       38.25.63.10     x.acme.com              # x client host\n'
            '\n'
            '# localhost name resolution is handled within DNS itself.\n'
            '#\t127.0.0.1       localhost\n'
            '#\t::1             localhost\n'
        )
        try:
            _write_hosts_file(existing)
        except OSError as exc:
            log_buffer.log('Hosts', f'Failed to create hosts file: {exc}')
            _record_hosts_error(error_details, exc)
            return None
        log_buffer.log('Hosts', 'hosts file was missing — created new default hosts file')
        return existing
    except OSError as exc:
        log_buffer.log('Hosts', f'Cannot read hosts file: {exc}')
        _record_hosts_error(error_details, exc)
        return None


def _prepare_hosts_entries_to_add(
    hosts: set[str],
    error_details: host_os.ErrorDetails | None,
) -> tuple[str, list[str]] | None:
    existing = _read_hosts_file_for_add(error_details)
    if existing is None:
        return None

    # Remove only the known Voidstrap marker before evaluating conflicts
    if not _remove_voidstrap_gu_acc_entries(hosts, error_details=error_details):
        return None
    try:
        existing = _read_hosts_text()
    except OSError as exc:
        log_buffer.log('Hosts', f'Cannot reread hosts file after Voidstrap cleanup: {exc}')
        _record_hosts_error(error_details, exc)
        return None

    entries = _parse_active_hosts_entries(existing)
    conflicts = _hosts_conflicts(hosts, entries)
    if conflicts:
        _log_hosts_conflicts(conflicts)
        _record_hosts_error(error_details, 'active conflicting hosts mappings detected')
        return None

    lines_to_add: list[str] = []
    required_ips = _required_hosts_loopbacks()
    for host in sorted(hosts):
        host_entries = entries.get(host.lower(), [])
        for ip in required_ips:
            entry = f'{ip} {host} {_HOSTS_MARKER}'
            if not any(str(e.get('ip', '')).lower() == ip for e in host_entries):
                lines_to_add.append(entry)
    return existing, lines_to_add


def _without_retired_routes(content: str, removed_hosts: set[str]) -> str:
    """Remove only Fleasion-owned aliases retired by a live feature change."""
    targets = {host.lower() for host in removed_hosts}
    kept: list[str] = []
    for line in content.splitlines(keepends=True):
        active, marker, suffix = line.partition(_HOSTS_MARKER)
        parts = active.split()
        if (
            not marker
            or suffix.strip()
            or '#' in active
            or len(parts) < 2
            or not _is_hosts_loopback_ip(parts[0])
        ):
            kept.append(line)
            continue
        names = [name for name in parts[1:] if name.lower() not in targets]
        if len(names) == len(parts) - 1:
            kept.append(line)
        elif names:
            kept.append(f'{parts[0]} {" ".join(names)} {marker}{suffix}')
    return ''.join(kept)


def _commit_hosts_entries(
    existing: str,
    lines_to_add: list[str],
    error_details: host_os.ErrorDetails | None,
    *,
    removed_hosts: set[str] | None = None,
) -> bool:
    new_content = _without_retired_routes(existing, removed_hosts) if removed_hosts else existing
    if lines_to_add:
        new_content = new_content.rstrip('\n') + '\n' + '\n'.join(lines_to_add) + '\n'
    if new_content == existing:
        log_buffer.log('Hosts', 'Exact active hosts entries already present, skipping')
        return True

    candidate_size = len(new_content.encode('utf-8', 'surrogateescape'))
    if candidate_size > _HOSTS_FILE_REPAIR_THRESHOLD_BYTES:
        _record_oversized_hosts_error(error_details, candidate_size)
        if error_details is not None:
            error_details.update(
                {
                    'error_code': ProxyStartError.HOSTS_ENTRIES_WOULD_EXCEED_LIMIT,
                    'error': (
                        f'Adding Fleasion mappings would make the hosts file {candidate_size} '
                        f'bytes, above the {_HOSTS_FILE_REPAIR_THRESHOLD_BYTES}-byte safety limit.'
                    ),
                    'hosts_size_before_write_bytes': len(
                        existing.encode('utf-8', 'surrogateescape')
                    ),
                }
            )
        log_buffer.log(
            'Hosts',
            'Refused hosts update because the new Fleasion mappings would exceed the safety limit',
        )
        return False

    try:
        _write_hosts_file(new_content)
    except PermissionError as exc:
        log_buffer.log('Hosts', f'Permission denied writing hosts file: {exc}')
        _record_hosts_error(error_details, exc)
        return False
    except OSError as exc:
        log_buffer.log('Hosts', f'Failed to write hosts file: {exc}')
        _record_hosts_error(error_details, exc)
        return False

    for entry in lines_to_add:
        ip, host = entry.split()[:2]
        log_buffer.log('Hosts', f'Added redirect: {host} -> {ip}')
    return True


def add_hosts_entries(
    hosts: set[str],
    error_details: host_os.ErrorDetails | None = None,
    *,
    removed_hosts: set[str] | None = None,
) -> bool:
    """Apply the desired hosts and retire obsolete managed routes in the same write.

    Returns True on success.  Skips entries already present.
    Creates the hosts file from the Windows default if it is missing.
    If *error_details* is provided and a write fails with PermissionError,
    it is populated with metadata for user-facing error notifications.
    """
    if host_os.IS_MACOS and not host_os.is_admin():
        return _add_hosts_entries_with_macos_helper(hosts, error_details)
    if hosts_file_is_oversized(error_details):
        return False

    prepared = _prepare_hosts_entries_to_add(hosts, error_details)
    if prepared is None:
        return False
    existing, lines_to_add = prepared
    return _commit_hosts_entries(existing, lines_to_add, error_details, removed_hosts=removed_hosts)


def remove_hosts_entries(
    hosts: set[str], error_details: host_os.ErrorDetails | None = None
) -> bool:
    """Full cleanup of all marked entries, plus legacy loopback mappings for *hosts*.

    Returns True if the hosts file is clean (entries removed or were already
    absent).  Returns False if the file could not be read or written — callers
    must NOT cancel the reboot guard in that case, so the next boot still cleans
    up automatically.
    """
    if host_os.IS_MACOS and not host_os.is_admin():
        if macos_proxy_helper.helper_clear_hosts():
            log_buffer.log('Hosts', 'Removed proxy hosts entries through macOS helper')
            return True
        _record_hosts_error(error_details, 'macOS proxy helper failed to clear hosts entries')
        return False

    if hosts_file_is_oversized(error_details):
        # The file may remain above the advisory threshold because it contains
        # legitimate VM/user mappings, but stale Fleasion redirects must still
        # be removed during rollback and shutdown. The bounded repair preserves
        # those mappings and atomically installs the cleaned file.
        return repair_hosts_file(
            hosts,
            error_details=error_details,
            require_safe_size=False,
        )

    def _record_error(exc: OSError) -> None:
        if error_details is None:
            return
        err_text = str(exc)
        all_attempts_exhausted = 'all strategies exhausted' in err_text.lower()
        error_details.clear()
        error_details.update(
            {
                'hosts_path': str(HOSTS_FILE),
                'hosts_directory': str(HOSTS_FILE.parent),
                'error': err_text,
                'all_attempts_exhausted': all_attempts_exhausted,
                'notify_user': isinstance(exc, PermissionError) or all_attempts_exhausted,
            }
        )

    try:
        existing = _read_hosts_text()
    except FileNotFoundError:
        existing = ''
    except OSError as exc:
        _record_error(exc)
        log_buffer.log('Hosts', f'Cannot check the hosts file for Fleasion entries: {exc}')
        return False

    lines = existing.splitlines(keepends=True)
    filtered = [
        line
        for line in lines
        if _HOSTS_MARKER not in line and not _hosts_line_has_target_loopback(line, hosts)
    ]

    if len(filtered) != len(lines):
        try:
            _write_hosts_file(''.join(filtered))
        except OSError as exc:
            _record_error(exc)
            log_buffer.log('Hosts', f'Failed to clean hosts file: {exc}')
            return False
        log_buffer.log('Hosts', 'Removed proxy hosts entries')
    return True


def cleanup_hosts_entries(
    hosts: set[str], error_details: host_os.ErrorDetails | None = None
) -> bool:
    """Remove owned hosts entries and finish the clean-exit bookkeeping."""
    if not remove_hosts_entries(hosts, error_details=error_details):
        return False
    dns.flush_dns()
    cancel_hosts_cleanup_on_reboot()
    return True
