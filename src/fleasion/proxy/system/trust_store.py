"""Fleasion's CA in the operating system trust stores."""

from __future__ import annotations

import base64
import hashlib
import os
import subprocess
from pathlib import Path

from fleasion.proxy.roblox_hosts import MODULE_INTERCEPT_HOSTS
from fleasion.utils import log_buffer
lazy from fleasion.utils.linux import proxy_helper as linux_proxy_helper

from . import host_os, roblox_ca

_CERTUTIL_EXE = str(
    Path(os.environ.get(host_os.SYSTEM_ROOT_ENV_KEY, r'C:\Windows')) / 'System32' / 'certutil.exe'
)


#
# Linux
#


def ensure_linux_system_trust_for_hosts(hosts: set[str], ca_cert_path: Path) -> bool:
    """Best-effort Linux system trust install before intercepting WebView-visible hosts."""
    if not host_os.IS_LINUX or not (set(hosts) & MODULE_INTERCEPT_HOSTS):
        return True
    if not ca_cert_path.is_file():
        log_buffer.log(
            'Certificate',
            f'Linux system trust-store install failed: CA certificate not found: {ca_cert_path}',
        )
        return False

    details = linux_proxy_helper.install_ca_into_linux_trust(
        ca_cert_path,
        install_system=True,
        install_nss=False,
    )
    system_value = details.get('system')
    system = system_value if isinstance(system_value, dict) else None
    if system is not None and system.get('ok'):
        return True
    if system is not None and system.get('error') == 'no_supported_system_trust_store':
        log_buffer.log(
            'Certificate',
            'Linux system trust-store install is unsupported on this distro; continuing with Sober cacert.pem trust only',
        )
        return True

    error = system.get('error') or system if system is not None else None
    log_buffer.log(
        'Certificate',
        f'Linux system trust-store install failed for WebView-visible intercepts: {error or details}',
    )
    return False


#
# Windows
#


def _ca_thumbprint_sha1(ca_pem: str) -> str:
    body = ''.join(
        line.strip() for line in ca_pem.splitlines() if line and not line.startswith('-----')
    )
    der = base64.b64decode(body)
    return hashlib.sha1(der, usedforsecurity=False).hexdigest().upper()


def _certutil_store_has_thumbprint(store_location: str, thumbprint: str) -> bool:
    try:
        result = host_os.run_binary_command(
            [_CERTUTIL_EXE, '-store', store_location, thumbprint],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Certificate', f'Windows {store_location} trust-store check failed: {exc}')
        return False
    text = ((result.stdout or b'') + (result.stderr or b'')).decode('utf-8', errors='replace')
    return result.returncode == 0 and thumbprint.lower() in text.replace(' ', '').lower()


def _certutil_fleasion_root_thumbprints(store_location: str) -> list[str]:
    try:
        result = host_os.run_binary_command(
            [_CERTUTIL_EXE, '-store', store_location],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log(
            'Certificate',
            f'Windows {store_location} trust-store enumeration failed: {exc}',
        )
        return []
    if result.returncode != 0:
        err = (result.stderr or result.stdout or b'').decode('utf-8', errors='replace').strip()
        log_buffer.log(
            'Certificate',
            f'Windows {store_location} trust-store enumeration failed: {err or result.returncode}',
        )
        return []

    entries: list[tuple[str | None, str]] = []
    current_hash: str | None = None
    current_text: list[str] = []
    for line in (result.stdout or b'').decode('utf-8', errors='replace').splitlines():
        stripped = line.strip()
        lower = stripped.lower()
        if lower.startswith('cert hash(sha1):'):
            if current_hash is not None:
                entries.append((current_hash, '\n'.join(current_text)))
            current_hash = stripped.split(':', 1)[1].strip().replace(' ', '').upper()
            current_text = [stripped]
        elif current_hash is not None:
            current_text.append(stripped)
    if current_hash is not None:
        entries.append((current_hash, '\n'.join(current_text)))

    return [
        thumbprint
        for thumbprint, text in entries
        if thumbprint and 'fleasion proxy ca' in text.lower()
    ]


def _certutil_delete_from_store(store_location: str, thumbprint: str) -> bool:
    try:
        result = host_os.run_binary_command(
            [_CERTUTIL_EXE, '-delstore', store_location, thumbprint],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log(
            'Certificate',
            f'Failed to remove stale CA {thumbprint} from Windows {store_location} store: {exc}',
        )
        return False
    if result.returncode == 0:
        return True
    err = (result.stderr or result.stdout or b'').decode('utf-8', errors='replace').strip()
    log_buffer.log(
        'Certificate',
        f'Failed to remove stale CA {thumbprint} from Windows {store_location} store: {err or result.returncode}',
    )
    return False


def install_ca_into_windows_root(ca_cert_path: Path, ca_pem: str) -> None:
    """Trust Fleasion's CA in the Windows machine root store for browsers/tools."""
    thumbprint = _ca_thumbprint_sha1(ca_pem)
    store_location = r'Root'
    stale_thumbprints = [
        stored_thumbprint
        for stored_thumbprint in _certutil_fleasion_root_thumbprints(store_location)
        if stored_thumbprint != thumbprint
    ]
    removed_count = sum(
        1
        for stored_thumbprint in stale_thumbprints
        if _certutil_delete_from_store(store_location, stored_thumbprint)
    )

    if _certutil_store_has_thumbprint(store_location, thumbprint):
        if removed_count:
            log_buffer.log(
                'Certificate',
                f'CA already trusted in Windows Root store (removed {removed_count} stale Fleasion CA entr{"y" if removed_count == 1 else "ies"})',
            )
        else:
            log_buffer.log('Certificate', 'CA already trusted in Windows Root store')
        return

    try:
        result = host_os.run_binary_command(
            [_CERTUTIL_EXE, '-addstore', '-f', store_location, str(ca_cert_path)],
            creationflags=host_os.windows_subprocess.CREATE_NO_WINDOW,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Certificate', f'Failed to install CA into Windows Root store: {exc}')
        return

    if result.returncode == 0:
        if removed_count:
            log_buffer.log(
                'Certificate',
                f'Installed CA into Windows Root store (removed {removed_count} stale Fleasion CA entr{"y" if removed_count == 1 else "ies"})',
            )
        else:
            log_buffer.log('Certificate', 'Installed CA into Windows Root store')
        return

    err = (result.stderr or result.stdout or b'').decode('utf-8', errors='replace').strip()
    log_buffer.log(
        'Certificate',
        f'Failed to install CA into Windows Root store: {err or result.returncode}',
    )


#
# macOS
#


def _macos_fleasion_keychain_thumbprints(keychain: str) -> list[str]:
    try:
        result = host_os.run_text_command(
            [
                'security',
                'find-certificate',
                '-a',
                '-p',
                '-c',
                'Fleasion Proxy CA',
                keychain,
            ],
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Certificate', f'macOS trust-store enumeration failed: {exc}')
        return []
    if result.returncode != 0:
        return []

    thumbprints: list[str] = []
    for match in roblox_ca.PEM_CERT_BLOCK_RE.finditer(result.stdout or ''):
        block = match.group(0)
        if roblox_ca.is_fleasion_ca_cert_block(block):
            thumbprint = _ca_thumbprint_sha1(block).upper()
            if thumbprint:
                thumbprints.append(thumbprint)
    return thumbprints


def _macos_delete_keychain_certificate(keychain: str, thumbprint: str) -> bool:
    try:
        result = host_os.run_text_command(
            ['security', 'delete-certificate', '-Z', thumbprint, keychain],
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log_buffer.log('Certificate', f'Failed to remove stale macOS CA {thumbprint}: {exc}')
        return False
    if result.returncode == 0:
        return True
    err = (result.stderr or result.stdout or '').strip()
    log_buffer.log(
        'Certificate',
        f'Failed to remove stale macOS CA {thumbprint}: {err or result.returncode}',
    )
    return False


def install_ca_into_macos_login_keychain(
    ca_cert_path: Path, ca_pem: str
) -> tuple[bool, host_os.ErrorDetails]:
    """Trust Fleasion's CA for HTTP clients launched by the signed-in user."""
    thumbprint = _ca_thumbprint_sha1(ca_pem).upper()
    keychain = str(Path.home() / 'Library' / 'Keychains' / 'login.keychain-db')
    stored_thumbprints = _macos_fleasion_keychain_thumbprints(keychain)
    stale_thumbprints = [stored for stored in stored_thumbprints if stored != thumbprint]
    removed = sum(
        1 for stored in stale_thumbprints if _macos_delete_keychain_certificate(keychain, stored)
    )
    if thumbprint in stored_thumbprints:
        return True, {
            'trusted': True,
            'changed': False,
            'removed_stale': removed,
            'keychain': keychain,
        }

    try:
        result = host_os.run_text_command(
            [
                '/usr/bin/security',
                'add-trusted-cert',
                '-r',
                'trustRoot',
                '-k',
                keychain,
                str(ca_cert_path),
            ],
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, {
            'trusted': False,
            'changed': False,
            'removed_stale': removed,
            'keychain': keychain,
            'error': f'{type(exc).__name__}: {exc}',
        }

    if result.returncode == 0:
        return True, {
            'trusted': True,
            'changed': True,
            'removed_stale': removed,
            'keychain': keychain,
        }
    error = (result.stderr or result.stdout or '').strip()
    return False, {
        'trusted': False,
        'changed': False,
        'removed_stale': removed,
        'keychain': keychain,
        'error': error or f'security exited with {result.returncode}',
    }
