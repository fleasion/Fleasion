"""Fleasion's CA in the cacert.pem bundles Roblox ships with.

Roblox's libcurl only trusts its own bundle, so the proxy's CA is added to
every installed version. A bundle Roblox truncated or replaced is reseeded
from a healthy copy first.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import time
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, TypeIs, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from cryptography.x509 import Certificate


import contextlib

lazy import certifi
lazy from cryptography.utils import CryptographyDeprecationWarning
lazy from cryptography.x509 import load_pem_x509_certificate
lazy from cryptography.x509.oid import NameOID

from fleasion.proxy.startup import proxy_certs
from fleasion.utils import format_count, log_buffer
from fleasion.utils.formats.json_types import as_object_list, is_object_dict
from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.macos import proxy_helper as macos_proxy_helper
from fleasion.utils.security.certs import get_ca_pem
lazy from fleasion.utils.linux import desktop as platform_linux
lazy from fleasion.utils.macos import desktop as platform_macos

from . import host_os, roblox_installs


class _CacertState(TypedDict):
    path: str
    install: str
    exists: bool
    size: int
    mtime_ns: int
    sha256: str
    total_certs: int
    fleasion_certs: int
    current_fleasion_certs: int
    healthy: bool
    health_reason: str
    error: str


type CacertInspection = _CacertState | host_os.ErrorDetails


def object_dict_list(value: object) -> list[dict[str, object]]:
    return [item for item in as_object_list(value) or [] if is_object_dict(item)]


def _is_cacert_state(value: object) -> TypeIs[_CacertState]:
    if not is_object_dict(value):
        return False
    string_fields = ('path', 'install', 'sha256', 'health_reason', 'error')
    int_fields = (
        'size',
        'mtime_ns',
        'total_certs',
        'fleasion_certs',
        'current_fleasion_certs',
    )
    return (
        all(isinstance(value.get(field), str) for field in string_fields)
        and all(isinstance(value.get(field), int) for field in int_fields)
        and isinstance(value.get('exists'), bool)
        and isinstance(value.get('healthy'), bool)
    )


PEM_CERT_BLOCK_RE = re.compile(
    r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----',
    re.DOTALL,
)
_CACERT_MIN_HEALTHY_CERTS = 2
_CACERT_MIN_HEALTHY_SIZE_BYTES = 4096
CACERT_LAUNCH_SETTLE_SECONDS = 2.5
CACERT_LAUNCH_POLL_SECONDS = 10.0
CACERT_LAUNCH_POLL_INTERVAL_SECONDS = 0.5
CACERT_RESTART_DEDUP_SECONDS = 8.0


def env_proxy_global_ca_patch_failure_is_fatal() -> bool:
    """Only Windows defers the hard CA gate to the resolved launch target."""
    return not host_os.IS_WINDOWS


#
# PEM blocks
#


def _normalize_newlines(text: str) -> str:
    """Normalize mixed newlines to LF for stable PEM comparisons."""
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _normalize_pem_block(pem_block: str) -> str:
    """Return a canonical PEM block representation (LF + trailing newline)."""
    return f'{_normalize_newlines(pem_block).strip()}\n'


def _fleasion_ca_identity(pem_block: str) -> tuple[Certificate, str | bytes, str | bytes]:
    with warnings.catch_warnings():
        warnings.filterwarnings(
            'ignore',
            category=CryptographyDeprecationWarning,
            message=r"Parsed a serial number which wasn't positive.*",
        )
        cert = load_pem_x509_certificate(pem_block.encode('utf-8'))
    cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    org_attrs = cert.subject.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
    cn = cn_attrs[0].value if cn_attrs else ''
    org = org_attrs[0].value if org_attrs else ''
    return cert, cn, org


def is_fleasion_ca_cert_block(pem_block: str) -> bool:
    """Return True if *pem_block* is a Fleasion self-signed CA cert."""
    try:
        cert, cn, org = _fleasion_ca_identity(pem_block)
    except ImportError, TypeError, ValueError:
        return False
    return cert.subject == cert.issuer and cn == 'Fleasion Proxy CA' and org == 'Fleasion'


def _analyze_and_strip_fleasion_cas(pem_bundle: str, current_ca_pem: str) -> tuple[str, int, int]:
    """Remove all Fleasion CA blocks and return (cleaned_text, fleasion_count, current_count)."""
    normalized_bundle = _normalize_newlines(pem_bundle)
    normalized_current = _normalize_pem_block(current_ca_pem)

    parts: list[str] = []
    last_end = 0
    fleasion_count = 0
    current_count = 0

    for match in PEM_CERT_BLOCK_RE.finditer(normalized_bundle):
        parts.append(normalized_bundle[last_end : match.start()])
        block = match.group(0)

        if is_fleasion_ca_cert_block(block):
            fleasion_count += 1
            if _normalize_pem_block(block) == normalized_current:
                current_count += 1
        else:
            parts.append(block)

        last_end = match.end()

    parts.append(normalized_bundle[last_end:])
    return ''.join(parts), fleasion_count, current_count


def _fleasion_ca_blocks(pem_bundle: str) -> list[str]:
    """Return normalized Fleasion CA PEM blocks found in *pem_bundle*."""
    blocks: list[str] = []
    for match in PEM_CERT_BLOCK_RE.finditer(_normalize_newlines(pem_bundle)):
        block = match.group(0)
        if is_fleasion_ca_cert_block(block):
            blocks.append(_normalize_pem_block(block))
    return blocks


#
# Bundle health
#


def _describe_cacert_state(ca_file: Path, ca_pem: str) -> _CacertState:
    """Return a stable diagnostic snapshot for a Roblox cacert.pem bundle."""
    state: _CacertState = {
        'path': str(ca_file),
        'install': ca_file.parent.parent.name
        if ca_file.parent.name == 'ssl'
        else ca_file.parent.name,
        'exists': False,
        'size': 0,
        'mtime_ns': 0,
        'sha256': '',
        'total_certs': 0,
        'fleasion_certs': 0,
        'current_fleasion_certs': 0,
        'healthy': False,
        'health_reason': 'missing_bundle',
        'error': '',
    }

    try:
        stat = ca_file.stat()
    except FileNotFoundError:
        return state
    except OSError as exc:
        state['health_reason'] = 'stat_error'
        state['error'] = str(exc)
        return state

    try:
        raw = ca_file.read_bytes()
    except OSError as exc:
        state['health_reason'] = 'read_error'
        state['error'] = str(exc)
        return state

    text = raw.decode('utf-8', errors='replace')
    total_count = len(PEM_CERT_BLOCK_RE.findall(_normalize_newlines(text)))
    _, fleasion_count, current_count = _analyze_and_strip_fleasion_cas(text, ca_pem)

    healthy = (
        stat.st_size >= _CACERT_MIN_HEALTHY_SIZE_BYTES
        and total_count >= _CACERT_MIN_HEALTHY_CERTS
        and fleasion_count == 1
        and current_count == 1
    )
    if stat.st_size < _CACERT_MIN_HEALTHY_SIZE_BYTES:
        health_reason = 'bundle_too_small'
    elif total_count < _CACERT_MIN_HEALTHY_CERTS:
        health_reason = 'too_few_certificates'
    elif fleasion_count == 0:
        health_reason = 'fleasion_ca_missing'
    elif fleasion_count != 1:
        health_reason = 'fleasion_ca_duplicate_or_stale'
    elif current_count != 1:
        health_reason = 'fleasion_ca_not_current'
    else:
        health_reason = 'healthy'

    state.update(
        {
            'exists': True,
            'size': stat.st_size,
            'mtime_ns': stat.st_mtime_ns,
            'sha256': hashlib.sha256(raw).hexdigest(),
            'total_certs': total_count,
            'fleasion_certs': fleasion_count,
            'current_fleasion_certs': current_count,
            'healthy': healthy,
            'health_reason': health_reason,
        }
    )
    return state


def _format_cacert_state(state: _CacertState) -> str:
    sha = str(state.get('sha256') or '')
    short_sha = sha[:12] if sha else 'none'
    error = state.get('error') or ''
    error_text = f', error={error}' if error else ''
    return (
        f'path={state.get("path")}, exists={"yes" if state.get("exists") else "no"}, '
        f'size={state.get("size")} bytes, mtime_ns={state.get("mtime_ns")}, '
        f'sha256={short_sha}, total certs={state.get("total_certs")}, '
        f'Fleasion certs={state.get("fleasion_certs")}, '
        f'current Fleasion certs={state.get("current_fleasion_certs")}, '
        f'healthy={"yes" if state.get("healthy") else "no"}, '
        f'reason={state.get("health_reason") or "unknown"}{error_text}'
    )


def log_cacert_state(
    ca_file: Path, ca_pem: str, reason: str, *, log_healthy: bool = False
) -> _CacertState:
    state = _describe_cacert_state(ca_file, ca_pem)
    is_problem = (
        not state.get('exists') or bool(state.get('error')) or not bool(state.get('healthy'))
    )

    if log_healthy or is_problem:
        log_buffer.log('Certificate', f'{reason}: {_format_cacert_state(state)}')

    if not state.get('exists'):
        log_buffer.log('Certificate', f'WARNING: CERTS FILE MISSING: {ca_file}')
    elif state.get('error'):
        log_buffer.log(
            'Certificate',
            f'Failed to inspect cacert.pem at {ca_file}: {state["error"]}',
        )
    elif not state.get('healthy'):
        log_buffer.log(
            'Certificate',
            f'WARNING: cacert.pem is not launch-healthy for {state.get("install")}: {_format_cacert_state(state)}',
        )
    return state


def _cacert_needs_seed(state: _CacertState) -> bool:
    """Return True when the base trust bundle is missing or clearly truncated."""
    return (
        not bool(state.get('exists'))
        or int(state.get('size') or 0) < _CACERT_MIN_HEALTHY_SIZE_BYTES
        or int(state.get('total_certs') or 0) < _CACERT_MIN_HEALTHY_CERTS
    )


#
# Writing bundles
#


def _clear_cacert_write_barriers(path: Path) -> None:
    """Clear OS write barriers that would block rewriting Roblox cacert.pem."""
    # File flags and chflags exist only on macOS and the BSDs
    try:
        flags: object = getattr(path.stat(), 'st_flags', 0)
    except OSError:
        flags = 0
    current_flags = flags if isinstance(flags, int) else 0
    chflags_value: object = getattr(os, 'chflags', None)
    if current_flags and callable(chflags_value):
        immutable_mask = 0
        for name in ('UF_IMMUTABLE', 'UF_APPEND', 'SF_IMMUTABLE', 'SF_APPEND'):
            bit: object = getattr(stat, name, 0)
            immutable_mask |= bit if isinstance(bit, int) else 0
        if immutable_mask:
            try:
                chflags = cast('Callable[[Path, int], None]', chflags_value)
                chflags(path, current_flags & ~immutable_mask)
            except OSError:
                pass

    try:
        mode = path.stat().st_mode
    except OSError:
        return

    desired_mode = mode | stat.S_IWRITE
    if path.is_dir():
        desired_mode |= stat.S_IXUSR
    if desired_mode == mode:
        return
    with contextlib.suppress(OSError):
        path.chmod(desired_mode)


def _prepare_cacert_target_for_write(ca_file: Path) -> None:
    """Make Roblox's ssl/cacert.pem destination writable before direct writes."""
    ssl_dir = ca_file.parent
    resource_dir = ssl_dir.parent

    if resource_dir.exists():
        _clear_cacert_write_barriers(resource_dir)
    if ssl_dir.exists():
        _clear_cacert_write_barriers(ssl_dir)
    else:
        ssl_dir.mkdir(exist_ok=True)
        _clear_cacert_write_barriers(ssl_dir)
    if ca_file.exists():
        _clear_cacert_write_barriers(ca_file)


def _cacert_is_read_only(ca_file: Path) -> bool:
    try:
        return ca_file.exists() and not bool(ca_file.stat().st_mode & stat.S_IWRITE)
    except OSError:
        return False


def _restore_cacert_read_only(ca_file: Path) -> None:
    try:
        if ca_file.exists():
            ca_file.chmod(ca_file.stat().st_mode & ~stat.S_IWRITE)
    except OSError:
        pass


def _healthy_cacert_source(ca_file: Path, ca_pem: str, dirs: list[Path]) -> Path | None:
    """Find another install with an intact base trust bundle suitable for seeding."""
    for candidate_dir in dirs:
        candidate = candidate_dir / 'ssl' / 'cacert.pem'
        if candidate == ca_file:
            continue
        state = _describe_cacert_state(candidate, ca_pem)
        if (
            bool(state.get('exists'))
            and not state.get('error')
            and int(state.get('size') or 0) >= _CACERT_MIN_HEALTHY_SIZE_BYTES
            and int(state.get('total_certs') or 0) >= _CACERT_MIN_HEALTHY_CERTS
        ):
            return candidate
    return None


def _seed_cacert_if_needed(
    ca_file: Path, state: _CacertState, install_name: str, ca_pem: str, dirs: list[Path]
) -> bool:
    """Replace a missing/truncated Windows/Linux Roblox bundle before CA upsert."""
    if not (host_os.IS_WINDOWS or host_os.IS_LINUX):
        return False
    if bool(state.get('error')):
        return False
    if not _cacert_needs_seed(state):
        return False

    source = _healthy_cacert_source(ca_file, ca_pem, dirs)
    if source is not None:
        restore_read_only = _cacert_is_read_only(ca_file)
        try:
            _prepare_cacert_target_for_write(ca_file)
            shutil.copy2(source, ca_file)
        except OSError as exc:
            log_buffer.log(
                'Certificate',
                f'Could not seed Roblox cacert.pem from local bundle for {install_name}: {exc}',
            )
        else:
            log_buffer.log(
                'Certificate',
                f'Seeded Roblox cacert.pem from healthy local bundle for {install_name}: {source}',
            )
            return True
        finally:
            if restore_read_only:
                _restore_cacert_read_only(ca_file)

    restore_read_only = False
    try:
        restore_read_only = _cacert_is_read_only(ca_file)
        _prepare_cacert_target_for_write(ca_file)
        shutil.copy2(certifi.where(), ca_file)
    except (ImportError, OSError) as exc:
        log_buffer.log('Certificate', f'Could not seed Roblox cacert.pem for {install_name}: {exc}')
        return False
    else:
        log_buffer.log(
            'Certificate',
            f'Seeded Roblox cacert.pem from Mozilla CA bundle for {install_name}',
        )
        return True
    finally:
        if restore_read_only:
            _restore_cacert_read_only(ca_file)


def _upsert_fleasion_ca_in_cacert(ca_file: Path, ca_pem: str) -> tuple[bool, int, int]:
    """Ensure exactly one current Fleasion CA exists in *ca_file*.

    Returns (changed, fleasion_count_before, current_count_before).
    """
    restore_read_only = _cacert_is_read_only(ca_file)
    _prepare_cacert_target_for_write(ca_file)
    try:
        existing = ca_file.read_text(encoding='utf-8', errors='replace') if ca_file.exists() else ''
        normalized_existing = _normalize_newlines(existing)

        cleaned, fleasion_count, current_count = _analyze_and_strip_fleasion_cas(existing, ca_pem)
        normalized_current = _normalize_pem_block(ca_pem)

        cleaned = cleaned.rstrip('\n')
        updated = f'{cleaned}\n{normalized_current}' if cleaned else normalized_current

        changed = updated != normalized_existing
        if changed:
            ca_file.write_text(updated, encoding='utf-8')

        return changed, fleasion_count, current_count
    finally:
        if restore_read_only:
            _restore_cacert_read_only(ca_file)


#
# Bootstrapper backups
#


def _normalize_bootstrapper_ca_backup(
    resource_dir: Path, ca_pem: str
) -> tuple[bool, host_os.ErrorDetails]:
    ca_file = resource_dir / 'ssl' / 'cacert.pem'
    bootstrapper = 'AppleBlox' if 'AppleBlox' in resource_dir.parts else 'Froststrap'
    changed, _fleasion_count, _current_count = _upsert_fleasion_ca_in_cacert(ca_file, ca_pem)
    state = log_cacert_state(
        ca_file,
        ca_pem,
        f'{bootstrapper} backup cacert.pem after normalization',
    )
    healthy = bool(state.get('healthy'))
    log_buffer.log(
        'Certificate',
        f'Normalized {bootstrapper} restore snapshot CA'
        if changed
        else f'{bootstrapper} restore snapshot CA already current',
    )
    return healthy, {
        'resource_dir': str(resource_dir),
        'ca_file': str(ca_file),
        'changed': changed,
        'healthy': healthy,
    }


def _patch_bootstrapper_ca_backups(ca_pem: str) -> tuple[bool, list[host_os.ErrorDetails]]:
    """Normalize bootstrapper snapshots that may restore managed Roblox files."""
    if not host_os.IS_MACOS:
        return True, []

    details: list[host_os.ErrorDetails] = []
    ok = True
    for resource_dir in platform_macos.find_bootstrapper_restore_resource_dirs():
        ca_file = resource_dir / 'ssl' / 'cacert.pem'
        bootstrapper = 'AppleBlox' if 'AppleBlox' in resource_dir.parts else 'Froststrap'
        try:
            healthy, detail = _normalize_bootstrapper_ca_backup(resource_dir, ca_pem)
        except (PermissionError, OSError, UnicodeDecodeError) as exc:
            ok = False
            details.append(
                {
                    'resource_dir': str(resource_dir),
                    'ca_file': str(ca_file),
                    'error': str(exc),
                    'healthy': False,
                }
            )
            log_buffer.log(
                'Certificate',
                f'Failed to normalize {bootstrapper} restore snapshot CA: {exc}',
            )
        else:
            ok = ok and healthy
            details.append(detail)
    return ok, details


#
# Installing
#


def _install_ca_into_roblox_with_helper(
    ca_pem: str, dirs: list[Path]
) -> tuple[bool, host_os.ErrorDetails]:
    installs: list[host_os.ErrorDetails] = []
    for roblox_dir in dirs:
        ca_file = roblox_dir / 'ssl' / 'cacert.pem'
        strip_all_fleasion_ca = False
        try:
            existing = (
                ca_file.read_text(encoding='utf-8', errors='replace') if ca_file.exists() else ''
            )
        except OSError as exc:
            log_buffer.log(
                'Certificate',
                f'Could not pre-read cacert.pem for {roblox_dir.name}; helper will try root read/write: {exc}',
            )
            existing = ''
            strip_all_fleasion_ca = True
        installs.append(
            {
                'resource_dir': str(roblox_dir),
                'remove_pems': _fleasion_ca_blocks(existing),
                'strip_all_fleasion_ca': strip_all_fleasion_ca,
            }
        )

    response = macos_proxy_helper.helper_patch_ca(ca_pem, installs)
    details: host_os.ErrorDetails = response or {
        'patched': [],
        'skipped': [],
        'failed': [{'error': 'macOS proxy helper did not return a CA patch response'}],
    }

    for key, label in (
        ('patched', 'patched'),
        ('skipped', 'already current'),
        ('failed', 'failed'),
    ):
        for item in object_dict_list(details.get(key)):
            path = item.get('ca_file') or item.get('resource_dir') or '(unknown)'
            if key == 'failed':
                log_buffer.log(
                    'Certificate',
                    f'macOS helper CA patch {label} for {path}: {item.get("error") or item.get("status") or "unknown error"}',
                )
            else:
                changed = 'changed' if item.get('changed') else 'unchanged'
                log_buffer.log(
                    'Certificate',
                    f'macOS helper CA patch {label} for {path} ({changed})',
                )

    all_healthy = bool(response and response.get('ok'))
    verified: list[_CacertState] = []
    for roblox_dir in dirs:
        state = log_cacert_state(
            roblox_dir / 'ssl' / 'cacert.pem',
            ca_pem,
            f'cacert.pem after macOS helper patch for {roblox_dir.name}',
        )
        verified.append(state)
        all_healthy = all_healthy and bool(state.get('healthy'))

    details['verified'] = verified
    return all_healthy, details


def _patch_roblox_ca_with_macos_helper(
    ca_pem: str, roblox_dir: Path
) -> tuple[bool, bool, host_os.ErrorDetails]:
    """Patch one macOS Roblox cacert.pem through the privileged helper.

    Returns (request_ok, changed, response_details).
    """
    ca_file = roblox_dir / 'ssl' / 'cacert.pem'
    strip_all_fleasion_ca = False
    try:
        existing = ca_file.read_text(encoding='utf-8', errors='replace') if ca_file.exists() else ''
    except OSError as exc:
        log_buffer.log(
            'Certificate',
            f'Could not pre-read cacert.pem for {roblox_dir.name}; helper will try root read/write: {exc}',
        )
        existing = ''
        strip_all_fleasion_ca = True

    response = macos_proxy_helper.helper_patch_ca(
        ca_pem,
        [
            {
                'resource_dir': str(roblox_dir),
                'remove_pems': _fleasion_ca_blocks(existing),
                'strip_all_fleasion_ca': strip_all_fleasion_ca,
            }
        ],
    )
    if not response:
        return (
            False,
            False,
            {
                'failed': [
                    {
                        'resource_dir': str(roblox_dir),
                        'error': 'macOS proxy helper did not return a CA patch response',
                    }
                ]
            },
        )

    changed = any(bool(item.get('changed')) for item in object_dict_list(response.get('patched')))
    for item in object_dict_list(response.get('failed')):
        path = item.get('ca_file') or item.get('resource_dir') or str(ca_file)
        log_buffer.log(
            'Certificate',
            f'macOS helper CA patch failed for {path}: {item.get("error") or item.get("status") or "unknown error"}',
        )
    for key, label in (('patched', 'patched'), ('skipped', 'already current')):
        for item in object_dict_list(response.get(key)):
            path = item.get('ca_file') or item.get('resource_dir') or str(ca_file)
            item_changed = 'changed' if item.get('changed') else 'unchanged'
            log_buffer.log(
                'Certificate',
                f'macOS helper CA patch {label} for {path} ({item_changed})',
            )
    return bool(response.get('ok')), changed, response


def _patch_single_roblox_ca(
    resource_dir: Path,
    ca_pem: str,
    seed_dirs: list[Path],
) -> tuple[_CacertState, host_os.ErrorDetails]:
    ca_file = resource_dir / 'ssl' / 'cacert.pem'
    _prepare_cacert_target_for_write(ca_file)
    pre_state = log_cacert_state(
        ca_file,
        ca_pem,
        f'cacert.pem health for {resource_dir.name}',
    )
    seeded = _seed_cacert_if_needed(ca_file, pre_state, resource_dir.name, ca_pem, seed_dirs)
    changed, fleasion_count, current_count = _upsert_fleasion_ca_in_cacert(ca_file, ca_pem)
    changed = changed or seeded
    post_state = log_cacert_state(
        ca_file,
        ca_pem,
        f'cacert.pem after startup patch for {resource_dir.name}',
    )
    already_current = fleasion_count == 1 and current_count == 1 and bool(post_state.get('healthy'))
    if changed and not already_current:
        stale_count = max(fleasion_count - current_count, 0)
        duplicate_current = max(current_count - 1, 0)
        removed_count = stale_count + duplicate_current
        if removed_count > 0:
            log_buffer.log(
                'Certificate',
                f'Refreshed CA in {resource_dir.name} '
                f'(removed {removed_count} stale/duplicate Fleasion CA entries)',
            )
        else:
            log_buffer.log('Certificate', f'Installed CA into {resource_dir.name}')
    elif changed:
        log_buffer.log('Certificate', f'Normalized CA bundle formatting in {resource_dir.name}')
    else:
        log_buffer.log('Certificate', f'CA already installed in {resource_dir.name}')
    return post_state, {
        'resource_dir': str(resource_dir),
        'ca_file': str(ca_file),
        'changed': changed,
    }


def install_ca_into_roblox(
    ca_pem: str, *, include_studio: bool = True
) -> tuple[bool, host_os.ErrorDetails]:
    """Ensure each Roblox ssl/cacert.pem has exactly one current Fleasion CA cert."""
    t0 = time.perf_counter()
    dirs = roblox_installs.find_roblox_dirs(include_studio=include_studio)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    if not dirs:
        log_buffer.log(
            'Certificate',
            f'No Roblox installs found to patch (scanned in {elapsed_ms} ms)',
        )
        return False, {'error': 'no_roblox_installs', 'dirs': []}
    log_buffer.log(
        'Certificate',
        f'Found {format_count(dirs, "Roblox install")} to patch (scanned in {elapsed_ms} ms)',
    )

    ok = True
    patched: list[host_os.ErrorDetails] = []
    failed: list[host_os.ErrorDetails] = []
    verified: list[_CacertState] = []
    details: host_os.ErrorDetails = {'patched': patched, 'failed': failed, 'verified': verified}
    helper_fallback_dirs: list[Path] = []
    for d in dirs:
        ca_file = d / 'ssl' / 'cacert.pem'
        try:
            post_state, patch_detail = _patch_single_roblox_ca(d, ca_pem, dirs)
        except (PermissionError, OSError, UnicodeDecodeError) as exc:
            log_buffer.log('Certificate', f'Failed to write CA for {d.name}: {exc}')
            failed.append({'resource_dir': str(d), 'ca_file': str(ca_file), 'error': str(exc)})
            ok = False
            if host_os.IS_MACOS and not host_os.is_admin():
                helper_fallback_dirs.append(d)
            continue

        verified.append(post_state)
        patched.append(patch_detail)
        post_healthy = bool(post_state.get('healthy'))
        ok = ok and post_healthy
        if not post_healthy:
            failed.append(
                {
                    'resource_dir': str(d),
                    'ca_file': str(ca_file),
                    'error': (
                        'cacert.pem was not launch-healthy after direct patch '
                        f'(reason={post_state.get("health_reason") or "unknown"})'
                    ),
                }
            )
            if host_os.IS_MACOS and not host_os.is_admin():
                helper_fallback_dirs.append(d)

    if helper_fallback_dirs:
        direct_failures = list(failed)
        helper_ok, helper_details = _install_ca_into_roblox_with_helper(
            ca_pem, helper_fallback_dirs
        )
        details['direct_failures'] = direct_failures
        details['helper'] = helper_details
        details['helper_required'] = not helper_ok
        fallback_keys = {str(path.resolve()).lower() for path in helper_fallback_dirs}
        retained_failures: list[host_os.ErrorDetails] = []
        for item in failed:
            resource_dir = item.get('resource_dir')
            if not isinstance(resource_dir, str):
                retained_failures.append(item)
                continue
            if str(Path(resource_dir).resolve()).lower() not in fallback_keys:
                retained_failures.append(item)
        failed = retained_failures
        details['failed'] = failed
        patched.extend(object_dict_list(helper_details.get('patched')))
        patched.extend(object_dict_list(helper_details.get('skipped')))
        failed.extend(object_dict_list(helper_details.get('failed')))
        verified.extend(
            item
            for item in object_dict_list(helper_details.get('verified'))
            if _is_cacert_state(item)
        )
        ok = helper_ok and not failed
    backup_ok, backup_details = _patch_bootstrapper_ca_backups(ca_pem)
    details['bootstrapper_backups'] = backup_details
    return ok and backup_ok, details


type _RunningCaPatchResult = tuple[_CacertState, _CacertState, bool, int, int]


#
# Running Roblox
#


def _patch_running_roblox_ca_file(
    ca_file: Path,
    ca_pem: str,
    roblox_dir: Path,
) -> _RunningCaPatchResult | None:
    pre_state = log_cacert_state(
        ca_file,
        ca_pem,
        f'cacert.pem before running-instance patch for {roblox_dir.name}',
    )
    pre_state_readable = bool(pre_state.get('exists')) and not bool(pre_state.get('error'))
    seeded = False
    if (
        (host_os.IS_WINDOWS or host_os.IS_LINUX)
        and _cacert_needs_seed(pre_state)
        and not pre_state.get('error')
    ):
        seed_dirs = roblox_installs.find_roblox_dirs(include_studio=False)
        if roblox_dir not in seed_dirs:
            seed_dirs.insert(0, roblox_dir)
        seeded = _seed_cacert_if_needed(ca_file, pre_state, roblox_dir.name, ca_pem, seed_dirs)

    direct_error: PermissionError | OSError | UnicodeDecodeError | None = None
    try:
        _prepare_cacert_target_for_write(ca_file)
        changed, fleasion_count, current_count = _upsert_fleasion_ca_in_cacert(ca_file, ca_pem)
        changed = changed or seeded
    except (PermissionError, OSError, UnicodeDecodeError) as exc:
        direct_error = exc
        changed = seeded
        fleasion_count = int(pre_state.get('fleasion_certs') or 0)
        current_count = int(pre_state.get('current_fleasion_certs') or 0)

    post_state = log_cacert_state(
        ca_file,
        ca_pem,
        f'cacert.pem after running-instance patch for {roblox_dir.name}',
    )
    if (
        host_os.IS_MACOS
        and not host_os.is_admin()
        and (direct_error is not None or not bool(post_state.get('healthy')))
    ):
        if direct_error is not None:
            log_buffer.log(
                'Certificate',
                'Direct macOS cacert.pem patch needs helper fallback for '
                f'{roblox_dir.name}: {direct_error}',
            )
        request_ok, helper_changed, helper_details = _patch_roblox_ca_with_macos_helper(
            ca_pem, roblox_dir
        )
        if not request_ok:
            log_buffer.log(
                'Certificate',
                'Failed to inject CA into running Roblox instance through '
                f'macOS helper: {helper_details}',
            )
            return None
        changed = changed or helper_changed
        post_state = log_cacert_state(
            ca_file,
            ca_pem,
            f'cacert.pem after running-instance helper patch for {roblox_dir.name}',
        )
        if not pre_state_readable:
            fleasion_count = int(post_state.get('fleasion_certs') or 0)
            current_count = int(post_state.get('current_fleasion_certs') or 0)
    elif direct_error is not None:
        raise direct_error

    return pre_state, post_state, changed, fleasion_count, current_count


def _splice_ca_patch_unneeded() -> bool:
    """Avoid legacy certificate modification for the selected live TLS transport."""
    splice_env = os.environ.get('FLEASION_SPLICE', '1').strip().lower()
    if splice_env in {'0', 'false', 'no', 'off'}:
        return False
    if host_os.IS_WINDOWS:
        return True
    if host_os.IS_MACOS:
        return False
    if host_os.IS_LINUX:
        installation = roblox_installs.selected_linux_client_installation()
        return installation is not None and installation.key in LinuxClientKey
    return False


def check_and_patch_running_roblox_ca(  # ruff: ignore[too-many-return-statements]
    exe_path: Path,
) -> bool:
    """Check if the currently running Roblox instance has our CA in its cacert.pem.

    Called when RobloxPlayerBeta.exe is detected launching at runtime.
    If the cert chain is stale/missing/incomplete it is normalized immediately
    and an alert is logged.

    Returns True if the cert bundle needed refresh (Roblox needs a restart).
    Returns False if already launch-healthy or the CA has not been generated.
    """
    if _splice_ca_patch_unneeded():
        return False
    ca_cert_path = proxy_certs.current_proxy_ca_dir() / 'ca.crt'
    if not ca_cert_path.exists():
        return False  # CA not generated yet - nothing to patch
    if roblox_installs.is_macos_studio_bundle_path(Path(exe_path)):
        log_buffer.log(
            'Certificate',
            f'Skipping macOS Roblox Studio CA patch for {Path(exe_path).name}',
        )
        return False
    ca_pem = get_ca_pem(ca_cert_path)
    if host_os.IS_MACOS:
        _patch_bootstrapper_ca_backups(ca_pem)
    if host_os.IS_MACOS:
        roblox_dir = platform_macos.resource_root_from_executable(exe_path) or exe_path.parent
    elif host_os.IS_LINUX:
        dirs = platform_linux.find_roblox_resource_dirs(include_studio=False)
        roblox_dir = dirs[0] if dirs else exe_path.parent
    else:
        roblox_dir = exe_path.parent
    ssl_dir = roblox_dir / 'ssl'
    ca_file = ssl_dir / 'cacert.pem'

    try:
        patch_result = _patch_running_roblox_ca_file(ca_file, ca_pem, roblox_dir)
    except (PermissionError, OSError) as exc:
        log_buffer.log('Certificate', f'Failed to inject CA into running Roblox instance: {exc}')
        return False
    if patch_result is None:
        return False
    pre_state, post_state, changed, fleasion_count, current_count = patch_result

    was_launch_healthy = bool(pre_state.get('healthy'))
    is_launch_healthy = bool(post_state.get('healthy'))
    already_current = fleasion_count == 1 and current_count == 1 and was_launch_healthy
    if already_current:
        log_buffer.log(
            'Certificate',
            f'Roblox launch detected: cacert.pem already launch-healthy for {roblox_dir.name}',
        )
        return False

    stale_count = max(fleasion_count - current_count, 0)
    duplicate_current = max(current_count - 1, 0)
    removed_count = stale_count + duplicate_current

    if current_count == 0:
        log_buffer.log(
            'Certificate',
            f'[ALERT] {exe_path.name} does not have a valid modified '
            'cacert.pem! It has been injected, you may need to relaunch it.',
        )
    elif removed_count > 0:
        log_buffer.log(
            'Certificate',
            f'[ALERT] {exe_path.name} had stale/duplicate Fleasion CAs in cacert.pem '
            f'({removed_count} removed). You may need to relaunch it.',
        )
    elif not was_launch_healthy or not is_launch_healthy:
        log_buffer.log(
            'Certificate',
            f'[ALERT] {exe_path.name} has an incomplete or unstable cacert.pem bundle. '
            'It has been normalized, you may need to relaunch it.',
        )

    if changed:
        log_buffer.log(
            'Certificate',
            f'CA injected into running Roblox instance: {roblox_dir.name}',
        )

    return changed or not was_launch_healthy or not is_launch_healthy
