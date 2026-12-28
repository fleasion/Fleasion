"""One-shot privileged Linux helper for hosts entries and port 443 relay.

A source install runs this file with the system Python, which can be much older
than Fleasion's own, so it sticks to syntax that Python 3.9 can parse.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import hashlib
import json
import os

try:
    import pwd
except ModuleNotFoundError:  # pragma: no cover - module is Linux-only at runtime
    pwd = None
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, cast, overload

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from types import FrameType
    from typing import TypeAlias

# ruff: disable[non-pep695-type-alias, quoted-type-alias]
JsonScalar: TypeAlias = 'str | int | float | bool | None'
JsonValue: TypeAlias = 'JsonScalar | list[JsonValue] | dict[str, JsonValue]'
JsonObject: TypeAlias = 'dict[str, JsonValue]'
# ruff: enable[non-pep695-type-alias, quoted-type-alias]


class _PasswdEntry(Protocol):
    @property
    def pw_gid(self) -> int: ...

    @property
    def pw_dir(self) -> str: ...


@dataclass
class _RuntimeArgs:
    owner_uid: int
    owner_gid: int
    backend_host: str
    backend_port: int
    listen_host: str
    listen_port: int
    config_dir: str
    ready_file: str
    stop_file: str
    hosts_file: str | None
    ca_cert: str | None
    hosts: str
    require_system_ca: bool
    parent_pid: int
    parent_start_time: str | None
    shutdown_requested: Callable[[], bool]
    owns_hosts_entries: bool = False


class _ParsedArgs(argparse.Namespace):
    install_system_ca: bool
    install_privileged_helper: bool
    cleanup_hosts: bool
    source_helper: str | None
    source_helper_needs_dispatch_flag: bool
    enable_promptless: bool
    require_system_ca: bool
    ca_cert: str | None
    backend_host: str
    backend_port: int | None
    listen_host: str
    listen_port: int
    hosts: str | None
    stop_file: str | None
    ready_file: str | None
    hosts_file: str | None
    config_dir: str | None
    owner_uid: int | None
    owner_gid: int | None
    parent_pid: int
    parent_start_time: str | None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        item
        for item in value  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if isinstance(item, str)
    ]


def _pwd_entry(uid: int) -> _PasswdEntry:
    if pwd is None:
        raise KeyError(uid)
    return pwd.getpwuid(uid)


_COMMAND_ERRORS = (OSError, subprocess.SubprocessError)
"""Named because the formatter strips the parentheses older Pythons need."""

HOSTS_FILE = Path('/etc/hosts')
HOSTS_MARKER = '# Fleasion proxy entry'
BUFFER_SIZE = 256 * 1024
PROXY_PORT = 443
BACKEND_PORT = 58443
CONFIG_DIR_NAME = 'Fleasion'
HELPER_READY_NAME = 'linux_proxy_helper.ready'
HELPER_STOP_NAME = 'linux_proxy_helper.stop'
HELPER_HOSTS_NAME = 'linux_proxy_helper.hosts.json'
PROXY_CA_RELATIVE = Path('proxy_ca') / 'ca.crt'
PROFILE_API_HOST = 'apis.roblox.com'
ALLOWED_PROXY_HOSTS = frozenset(
    {
        'apis.roblox.com',
        'assetdelivery.roblox.com',
        'contentdelivery.roblox.com',
        'clientsettings.roblox.com',
        'clientsettingscdn.roblox.com',
        'fts.rbxcdn.com',
        'gamejoin.roblox.com',
        'thumbnails.roblox.com',
    }
)
SYSTEM_CA_NAME = 'fleasion-proxy-ca.crt'
SYSTEM_CA_DIRS = (
    Path('/usr/local/share/ca-certificates'),
    Path('/etc/pki/ca-trust/source/anchors'),
)
BOOT_GUARD_SERVICE = 'fleasion-hosts-restore.service'
BOOT_GUARD_PATH = Path('/etc/systemd/system') / BOOT_GUARD_SERVICE
INSTALLED_HELPER_PATH = Path('/usr/local/libexec/fleasion-linux-proxy-helper')
INSTALLED_HELPER_SCRIPT_PATH = Path('/usr/local/libexec/fleasion-linux-proxy-helper.py')
INSTALLED_HELPER_METADATA_PATH = Path(
    '/usr/local/libexec/fleasion-linux-proxy-helper.metadata.json'
)
HELPER_METADATA_VERSION = 1
POLKIT_ACTION_NAMESPACE = 'com.fleasion.proxy-helper'
POLKIT_RUN_ACTION_ID = f'{POLKIT_ACTION_NAMESPACE}.run'
POLKIT_INSTALL_CA_ACTION_ID = f'{POLKIT_ACTION_NAMESPACE}.install-system-ca'
POLKIT_POLICY_PATH = Path('/usr/share/polkit-1/actions') / f'{POLKIT_ACTION_NAMESPACE}.policy'
LEGACY_POLKIT_POLICY_PATH = (
    Path('/usr/local/share/polkit-1/actions') / f'{POLKIT_ACTION_NAMESPACE}.policy'
)
POLKIT_PROMPTLESS_RULE_PATH = Path('/etc/polkit-1/rules.d/49-fleasion-proxy-helper.rules')


def _host_subprocess_env() -> dict[str, str]:
    """Run host tools without PyInstaller's private shared-library path."""
    env = os.environ.copy()
    original_library_path = env.pop('LD_LIBRARY_PATH_ORIG', None)
    if original_library_path is not None:
        if original_library_path:
            env['LD_LIBRARY_PATH'] = original_library_path
        else:
            env.pop('LD_LIBRARY_PATH', None)
        return env

    bundle_root = getattr(sys, '_MEIPASS', None)
    library_path = env.get('LD_LIBRARY_PATH')
    if bundle_root and library_path:
        entries = [
            entry
            for entry in library_path.split(os.pathsep)
            if entry and Path(entry).resolve() != Path(bundle_root).resolve()
        ]
        if entries:
            env['LD_LIBRARY_PATH'] = os.pathsep.join(entries)
        else:
            env.pop('LD_LIBRARY_PATH', None)
    return env


@overload
def _run_host_command(
    cmd: list[str],
    *,
    capture_output: bool = False,
    text: Literal[True],
    encoding: str,
    errors: str,
    timeout: float,
) -> subprocess.CompletedProcess[str]: ...


@overload
def _run_host_command(
    cmd: list[str],
    *,
    capture_output: bool = False,
    text: Literal[False] = False,
    encoding: None = None,
    errors: None = None,
    timeout: float,
) -> subprocess.CompletedProcess[bytes]: ...


def _run_host_command(
    cmd: list[str],
    *,
    capture_output: bool = False,
    text: bool = False,
    encoding: str | None = None,
    errors: str | None = None,
    timeout: float,
) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
    if text:
        return subprocess.run(
            cmd,
            env=_host_subprocess_env(),
            capture_output=capture_output,
            text=True,
            encoding=encoding,
            errors=errors,
            timeout=timeout,
            check=False,
            shell=False,
        )
    return subprocess.run(
        cmd,
        env=_host_subprocess_env(),
        capture_output=capture_output,
        timeout=timeout,
        check=False,
        shell=False,
    )


def _log(message: str) -> None:
    print(message, flush=True)


def _polkit_policy_xml() -> str:
    helper = str(INSTALLED_HELPER_PATH)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policyconfig PUBLIC "-//freedesktop//DTD polkit Policy Configuration 1.0//EN"
"http://www.freedesktop.org/software/polkit/policyconfig-1.dtd">
<policyconfig>
  <vendor>Fleasion</vendor>
  <vendor_url>https://github.com/fleasion/Fleasion</vendor_url>

  <action id="{POLKIT_RUN_ACTION_ID}">
    <description>Run the Fleasion Linux proxy helper</description>
    <message>Authentication is required to let Fleasion update Roblox proxy hosts and run its local port-443 relay.</message>
    <defaults>
      <allow_any>no</allow_any>
      <allow_inactive>no</allow_inactive>
      <allow_active>yes</allow_active>
    </defaults>
    <annotate key="org.freedesktop.policykit.exec.path">{helper}</annotate>
    <annotate key="org.freedesktop.policykit.exec.argv1">--backend-port</annotate>
  </action>

  <action id="{POLKIT_INSTALL_CA_ACTION_ID}">
    <description>Install the Fleasion proxy CA into Linux system trust</description>
    <message>Authentication is required to trust Fleasion's proxy CA for system WebView traffic.</message>
    <defaults>
      <allow_any>no</allow_any>
      <allow_inactive>no</allow_inactive>
      <allow_active>auth_admin</allow_active>
    </defaults>
    <annotate key="org.freedesktop.policykit.exec.path">{helper}</annotate>
    <annotate key="org.freedesktop.policykit.exec.argv1">--install-system-ca</annotate>
  </action>
</policyconfig>
"""


def _polkit_promptless_rule() -> str:
    return f"""polkit.addRule(function(action, subject) {{
    if (action.id == "{POLKIT_RUN_ACTION_ID}" &&
        subject.local && subject.active &&
        (subject.isInGroup("sudo") || subject.isInGroup("wheel"))) {{
        return polkit.Result.YES;
    }}
}});
"""


if TYPE_CHECKING:
    _ = _polkit_promptless_rule


def _install_root_file(target: Path, content: bytes, mode: int) -> None:
    """Replace a file in one step, so a crash leaves the old one or the new one.

    This also works while the old file is a program that is still running.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=f'.{target.name}.', dir=target.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            os.chown(temporary, 0, 0)
            temporary.chmod(mode)
            os.fsync(handle.fileno())
        except OSError:
            temporary.unlink()
            raise
    temporary.replace(target)


def _helper_install_metadata(
    payload: bytes, *, source_helper_needs_dispatch_flag: bool
) -> JsonObject:
    return {
        'metadata_version': HELPER_METADATA_VERSION,
        'source_sha256': hashlib.sha256(payload).hexdigest(),
        'source_helper_needs_dispatch_flag': bool(source_helper_needs_dispatch_flag),
    }


def _install_helper_files(
    source: Path,
    *,
    source_helper_needs_dispatch_flag: bool,
) -> JsonObject:
    payload = source.read_bytes()
    metadata = _helper_install_metadata(
        payload,
        source_helper_needs_dispatch_flag=source_helper_needs_dispatch_flag,
    )
    if source_helper_needs_dispatch_flag:
        _install_root_file(INSTALLED_HELPER_SCRIPT_PATH, payload, 0o755)
        wrapper = (
            '#!/bin/sh\n'
            f'exec {shlex.quote(str(INSTALLED_HELPER_SCRIPT_PATH))} --linux-proxy-helper "$@"\n'
        )
        _install_root_file(INSTALLED_HELPER_PATH, wrapper.encode(), 0o755)
    elif source.suffix == '.py':
        python = shutil.which('python3') or '/usr/bin/env python3'
        _install_root_file(INSTALLED_HELPER_SCRIPT_PATH, payload, 0o755)
        wrapper = (
            f'#!/bin/sh\nexec {python} {shlex.quote(str(INSTALLED_HELPER_SCRIPT_PATH))} "$@"\n'
        )
        _install_root_file(INSTALLED_HELPER_PATH, wrapper.encode(), 0o755)
    else:
        _install_root_file(INSTALLED_HELPER_PATH, payload, 0o755)

    policy_xml = _polkit_policy_xml().encode()
    _install_root_file(POLKIT_POLICY_PATH, policy_xml, 0o644)
    _install_root_file(LEGACY_POLKIT_POLICY_PATH, policy_xml, 0o644)

    # Last, since it tells the app that everything else is in place
    metadata_json = json.dumps(metadata, sort_keys=True, separators=(',', ':')) + '\n'
    _install_root_file(INSTALLED_HELPER_METADATA_PATH, metadata_json.encode(), 0o644)
    return {
        'ok': True,
        'helper': str(INSTALLED_HELPER_PATH),
        'helper_metadata': metadata,
        'policy': str(POLKIT_POLICY_PATH),
        'legacy_policy': str(LEGACY_POLKIT_POLICY_PATH),
        'promptless_rule': None,
    }


def _install_privileged_helper(
    source_helper: str | None,
    *,
    enable_promptless: bool = False,
    source_helper_needs_dispatch_flag: bool = False,
    ca_cert: str | None = None,
) -> JsonObject:
    del enable_promptless
    source = Path(source_helper or '').resolve(strict=False)
    if not source.is_file() or source.is_symlink():
        return {'ok': False, 'error': f'helper source is not a real file: {source}'}

    try:
        details = _install_helper_files(
            source,
            source_helper_needs_dispatch_flag=source_helper_needs_dispatch_flag,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return {'ok': False, 'error': str(exc)}

    if ca_cert:
        system_ca: JsonObject
        try:
            ca_path = _validate_install_system_ca_args(ca_cert)
            system_ca = _install_system_ca(ca_path)
        except (OSError, RuntimeError, ValueError) as exc:
            system_ca = {'ok': False, 'error': str(exc)}
        details['system_ca'] = system_ca
        if not system_ca.get('ok') and system_ca.get('error') != 'no_supported_system_trust_store':
            details['ok'] = False
            details['error'] = system_ca.get('error') or system_ca
    return details


def _linux_process_state_and_start_time(pid: int) -> tuple[str | None, str | None]:
    content = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8', errors='replace')
    try:
        _before, after_comm = content.rsplit(')', 1)
    except ValueError:
        return None, None
    fields = after_comm.strip().split()
    state = fields[0] if fields else None
    start_time = fields[19] if len(fields) > 19 else None
    return state, start_time


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    else:
        return True


def _parent_alive(pid: int, expected_start_time: str | None = None) -> bool:
    if pid <= 0:
        return True
    if sys.platform.startswith('linux'):
        try:
            state, start_time = _linux_process_state_and_start_time(pid)
        except FileNotFoundError:
            return False
        except OSError:
            state, start_time = None, None
        if state == 'Z':
            return False
        if expected_start_time and start_time and start_time != str(expected_start_time):
            return False
        if state is not None:
            return True
    return _pid_exists(pid)


def _path_is_within(path: Path, parent: Path) -> bool:
    return parent in {path, *path.parents}


def _reject_symlink(path: Path, label: str) -> None:
    try:
        if path.is_symlink():
            msg = f'{label} must not be a symlink: {path}'
            raise RuntimeError(msg)
    except OSError as exc:
        msg = f'could not inspect {label}: {exc}'
        raise RuntimeError(msg) from exc


def _pkexec_uid() -> int | None:
    raw_uid = os.environ.get('PKEXEC_UID')
    if not raw_uid:
        return None
    try:
        return int(raw_uid)
    except ValueError as exc:
        msg = f'invalid PKEXEC_UID: {raw_uid}'
        raise RuntimeError(msg) from exc


def _validate_user_context(args: _RuntimeArgs) -> tuple[int, int, Path]:
    expected_uid = _pkexec_uid()
    owner_uid = int(args.owner_uid)
    if expected_uid is not None and owner_uid != expected_uid:
        msg = 'owner uid does not match invoking user'
        raise RuntimeError(msg)

    try:
        pw_entry = _pwd_entry(owner_uid)
    except KeyError as exc:
        msg = f'unknown owner uid: {owner_uid}'
        raise RuntimeError(msg) from exc

    owner_gid = int(args.owner_gid)
    if owner_gid != int(pw_entry.pw_gid):
        msg = 'owner gid does not match invoking user primary group'
        raise RuntimeError(msg)

    user_home = Path(pw_entry.pw_dir).resolve()
    if user_home == Path('/'):
        msg = 'refusing to use / as invoking user home'
        raise RuntimeError(msg)
    return owner_uid, owner_gid, user_home


def _validate_config_paths(args: _RuntimeArgs, user_home: Path) -> Path:
    config_dir = Path(args.config_dir).resolve(strict=False)
    if config_dir.name != CONFIG_DIR_NAME or not _path_is_within(config_dir, user_home):
        msg = f'config dir must be the invoking user Fleasion config dir: {config_dir}'
        raise RuntimeError(msg)
    if config_dir.exists() and (not config_dir.is_dir() or config_dir.is_symlink()):
        msg = f'config dir must be a real directory: {config_dir}'
        raise RuntimeError(msg)

    expected_paths = {
        'ready file': config_dir / HELPER_READY_NAME,
        'stop file': config_dir / HELPER_STOP_NAME,
        'hosts update file': config_dir / HELPER_HOSTS_NAME,
    }
    provided_paths = {
        'ready file': Path(args.ready_file).resolve(strict=False),
        'stop file': Path(args.stop_file).resolve(strict=False),
        'hosts update file': (
            Path(args.hosts_file).resolve(strict=False) if args.hosts_file else None
        ),
    }
    for label, expected in expected_paths.items():
        provided = provided_paths[label]
        if provided != expected:
            msg = f'{label} must be {expected}'
            raise RuntimeError(msg)
        _reject_symlink(expected, label)

    ca_cert = getattr(args, 'ca_cert', None)
    if ca_cert:
        ca_path = Path(ca_cert).resolve(strict=False)
        expected_ca = config_dir / PROXY_CA_RELATIVE
        if ca_path != expected_ca:
            msg = f'CA certificate must be {expected_ca}'
            raise RuntimeError(msg)
        _reject_symlink(ca_path, 'CA certificate')
    return config_dir


@contextlib.contextmanager
def _acting_as_user(uid: int, gid: int) -> Generator[None]:
    """Create and remove the invoking user's files as that user inside the block."""
    if os.geteuid() != 0:
        yield
        return

    root_gid = os.getegid()
    root_groups = os.getgroups()
    try:
        # Root has to give up its groups before it gives up the user ID
        os.setgroups([gid])
        os.setegid(gid)
        os.seteuid(uid)
        yield
    finally:
        os.seteuid(0)
        os.setegid(root_gid)
        os.setgroups(root_groups)


def _safe_write_user_file(path: Path, content: str, uid: int, gid: int, mode: int = 0o600) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW

    with _acting_as_user(uid, gid):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, flags, mode)
        try:
            data = content.encode('utf-8')
            os.write(fd, data)
            os.fchmod(fd, mode)
        finally:
            os.close(fd)


def _validate_runtime_args(args: _RuntimeArgs) -> tuple[int, int]:
    if args.backend_host != '127.0.0.1':
        msg = 'backend host must be 127.0.0.1'
        raise RuntimeError(msg)
    if args.backend_port != BACKEND_PORT:
        msg = f'backend port must be {BACKEND_PORT}'
        raise RuntimeError(msg)
    if args.listen_host != '127.0.0.1':
        msg = 'listen host must be 127.0.0.1'
        raise RuntimeError(msg)
    if args.listen_port != PROXY_PORT:
        msg = f'listen port must be {PROXY_PORT}'
        raise RuntimeError(msg)

    owner_uid, owner_gid, user_home = _validate_user_context(args)
    _validate_config_paths(args, user_home)
    return owner_uid, owner_gid


def _validate_install_system_ca_args(ca_cert: str | None) -> Path:
    ca_path = Path(ca_cert or '').resolve(strict=False)
    invoking_uid = _pkexec_uid()
    if invoking_uid is None:
        _reject_symlink(ca_path, 'CA certificate')
        _validate_fleasion_ca_certificate(ca_path)
        return ca_path

    try:
        user_home = Path(_pwd_entry(invoking_uid).pw_dir).resolve()
    except KeyError as exc:
        msg = f'unknown invoking uid: {invoking_uid}'
        raise RuntimeError(msg) from exc
    if (
        ca_path.name != PROXY_CA_RELATIVE.name
        or ca_path.parent.name != PROXY_CA_RELATIVE.parent.name
        or ca_path.parent.parent.name != CONFIG_DIR_NAME
        or not _path_is_within(ca_path, user_home)
    ):
        msg = 'CA certificate must be the invoking user Fleasion proxy CA'
        raise RuntimeError(msg)
    _reject_symlink(ca_path, 'CA certificate')
    _validate_fleasion_ca_certificate(ca_path)
    return ca_path


def _validate_fleasion_ca_certificate(ca_path: Path) -> None:
    """Reject non-Fleasion CA material before installing system trust."""
    try:
        ca_pem = ca_path.read_bytes()
    except OSError as exc:
        msg = f'CA certificate could not be read: {exc}'
        raise RuntimeError(msg) from exc
    _validate_fleasion_ca_pem(ca_pem)


def _validate_fleasion_ca_pem(ca_pem: bytes) -> None:
    # Only this check needs the package, and a system Python may not have it
    try:
        from cryptography import x509  # ruff: ignore[import-outside-top-level]
        from cryptography.x509.oid import NameOID  # ruff: ignore[import-outside-top-level]
    except ImportError as exc:
        msg = f'could not load certificate validator: {exc}'
        raise RuntimeError(msg) from exc

    try:
        cert = x509.load_pem_x509_certificate(ca_pem)
    except Exception as exc:
        msg = f'CA certificate is not a valid PEM certificate: {exc}'
        raise RuntimeError(msg) from exc

    cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    org_attrs = cert.subject.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
    common_name = cn_attrs[0].value if cn_attrs else ''
    organization = org_attrs[0].value if org_attrs else ''
    if (
        cert.subject != cert.issuer
        or common_name != 'Fleasion Proxy CA'
        or organization != 'Fleasion'
    ):
        msg = 'CA certificate is not Fleasion Proxy CA'
        raise RuntimeError(msg)

    try:
        basic_constraints = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound as exc:
        msg = 'CA certificate is missing basic constraints'
        raise RuntimeError(msg) from exc
    if not basic_constraints.ca:
        msg = 'CA certificate is not marked as a certificate authority'
        raise RuntimeError(msg)

    try:
        key_usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    except x509.ExtensionNotFound as exc:
        msg = 'CA certificate is missing key usage'
        raise RuntimeError(msg) from exc
    if not key_usage.key_cert_sign:
        msg = 'CA certificate is not allowed to sign certificates'
        raise RuntimeError(msg)


def _validate_hosts(hosts: set[str]) -> set[str]:
    normalized = {str(host).strip().lower() for host in hosts if str(host).strip()}
    if not normalized:
        msg = 'no hosts supplied'
        raise RuntimeError(msg)
    invalid = sorted(normalized - ALLOWED_PROXY_HOSTS)
    if invalid:
        msg = f'unsupported hosts requested: {", ".join(invalid)}'
        raise RuntimeError(msg)
    return normalized


def _read_hosts_update(path: Path) -> set[str]:
    _reject_symlink(path, 'hosts update file')
    payload: object = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(payload, dict):
        payload_map = cast('dict[object, object]', payload)
        raw_hosts: object = payload_map.get('hosts')
    else:
        raw_hosts = payload
    if not isinstance(raw_hosts, list):
        msg = 'hosts update must contain a hosts list'
        raise TypeError(msg)
    hosts = cast('list[object]', raw_hosts)
    return _validate_hosts({str(host) for host in hosts})


def _clean_hosts_content(content: str) -> str:
    def _is_fleasion_line(line: str) -> bool:
        if HOSTS_MARKER in line:
            return True
        active = line.split('#', 1)[0].strip()
        parts = active.split()
        return (
            len(parts) >= 2
            and parts[0] == '127.0.0.1'
            and any(host.lower() in ALLOWED_PROXY_HOSTS for host in parts[1:])
        )

    return ''.join(
        line for line in content.splitlines(keepends=True) if not _is_fleasion_line(line)
    )


def _hosts_content_has_loopback_entries(content: str, hosts: set[str]) -> bool:
    required = {host.strip().lower() for host in hosts if host.strip()}
    found: set[str] = set()
    for raw_line in content.splitlines():
        active = raw_line.split('#', 1)[0].strip()
        if not active:
            continue
        parts = active.split()
        if len(parts) < 2 or parts[0] != '127.0.0.1':
            continue
        for hostname in parts[1:]:
            host = hostname.strip().lower()
            if host in required:
                found.add(host)
    return required <= found


def _hosts_file_has_loopback_entries(hosts: set[str]) -> bool:
    try:
        content = HOSTS_FILE.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False
    return _hosts_content_has_loopback_entries(content, hosts)


def _read_hosts() -> str:
    """Read the hosts file so that writing it back restores every other byte."""
    return HOSTS_FILE.read_bytes().decode('utf-8', errors='surrogateescape')


def _write_hosts(content: str) -> None:
    original = HOSTS_FILE.read_bytes() if HOSTS_FILE.exists() else b''
    try:
        HOSTS_FILE.write_bytes(content.encode('utf-8', errors='surrogateescape'))
    except OSError:
        # Writing empties the file first, so a full disk would cut it short
        with contextlib.suppress(OSError):
            HOSTS_FILE.write_bytes(original)
        raise


def _is_read_only_filesystem_error(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, OSError) and current.errno == errno.EROFS:
            return True
        current = current.__cause__ if isinstance(current.__cause__, BaseException) else None
    return 'read-only file system' in str(exc).lower()


def _path_on_read_only_mount(path: Path) -> bool:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    try:
        flags = os.statvfs(candidate).f_flag
    except OSError:
        return False
    return bool(flags & getattr(os, 'ST_RDONLY', 1))


def _system_hosts_path_is_read_only() -> bool:
    return (
        _path_on_read_only_mount(HOSTS_FILE)
        or _path_on_read_only_mount(HOSTS_FILE.parent)
        or _path_on_read_only_mount(Path('/'))
    )


def _host_failure_payload(args: _RuntimeArgs, exc: BaseException) -> JsonObject:
    payload: JsonObject = {
        'ok': False,
        'error': str(exc),
        'hosts_path': str(HOSTS_FILE),
    }
    if _is_read_only_filesystem_error(exc):
        payload['code'] = 'linux_hosts_read_only'
        payload['system_read_only'] = _system_hosts_path_is_read_only()
        hosts = sorted(
            host.strip().lower() for host in str(args.hosts or '').split(',') if host.strip()
        )
        host_values: list[JsonValue] = [*hosts]
        payload['hosts'] = host_values
    return payload


def _clear_hosts() -> None:
    try:
        existing = _read_hosts()
    except FileNotFoundError:
        return
    cleaned = _clean_hosts_content(existing)
    if cleaned != existing:
        _write_hosts(cleaned)


def _systemctl() -> str | None:
    systemctl = shutil.which('systemctl')
    if systemctl and BOOT_GUARD_PATH.parent.is_dir():
        return systemctl
    return None


def _boot_guard_command() -> str:
    hosts_file = shlex.quote(str(HOSTS_FILE))
    remove_marked_lines = shlex.quote(f'/{HOSTS_MARKER}/d')
    service = shlex.quote(BOOT_GUARD_SERVICE)
    unit_path = shlex.quote(str(BOOT_GUARD_PATH))

    # Early in boot any step can fail, and writing the hosts file from a missing
    # copy would empty it. The guard then stays installed for the next boot
    return (
        'tmp=$(mktemp) && '
        f'sed {remove_marked_lines} {hosts_file} > "$tmp" && '
        f'cat "$tmp" > {hosts_file} && {{ '
        'rm -f "$tmp"; '
        f'systemctl disable {service} >/dev/null 2>&1 || true; '
        f'rm -f {unit_path}; '
        'systemctl daemon-reload >/dev/null 2>&1 || true; }'
    )


def _run_systemctl(systemctl: str, *args: str) -> subprocess.CompletedProcess[str]:
    return _run_host_command(
        [systemctl, *args],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=10,
    )


def _write_boot_guard_unit(unit: str) -> None:
    BOOT_GUARD_PATH.write_text(unit, encoding='utf-8')
    BOOT_GUARD_PATH.chmod(0o644)


def _install_boot_guard() -> bool:
    """Install a one-shot boot cleanup for power-loss/system-crash recovery."""
    systemctl = _systemctl()
    if not systemctl:
        _log('Linux hosts boot guard skipped: systemd/systemctl not available')
        return False

    unit = f"""[Unit]
Description=Restore /etc/hosts after an unclean Fleasion proxy shutdown
DefaultDependencies=no
After=local-fs.target
Before=network-pre.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c {shlex.quote(_boot_guard_command())}

[Install]
WantedBy=multi-user.target
"""
    try:
        _write_boot_guard_unit(unit)
        for args in (('daemon-reload',), ('enable', BOOT_GUARD_SERVICE)):
            result = _run_systemctl(systemctl, *args)
            if result.returncode != 0:
                err = (result.stderr or result.stdout or str(result.returncode)).strip()
                _log(f'Linux hosts boot guard command failed ({args[0]}): {err}')
                return False
    except (OSError, subprocess.SubprocessError) as exc:
        _log(f'Linux hosts boot guard install failed: {exc}')
        return False

    _log(f'Linux hosts boot guard installed: {BOOT_GUARD_PATH}')
    return True


def _remove_boot_guard() -> bool:
    systemctl = _systemctl()
    ok = True
    if systemctl:
        try:
            result = _run_systemctl(systemctl, 'disable', BOOT_GUARD_SERVICE)
            ok = ok and result.returncode == 0
        except _COMMAND_ERRORS:
            ok = False
    try:
        BOOT_GUARD_PATH.unlink(missing_ok=True)
    except OSError:
        ok = False
    if systemctl:
        try:
            result = _run_systemctl(systemctl, 'daemon-reload')
            ok = ok and result.returncode == 0
        except _COMMAND_ERRORS:
            ok = False
    if ok:
        _log('Linux hosts boot guard removed')
    else:
        _log('Linux hosts boot guard removal was incomplete')
    return ok


def _apply_hosts(hosts: set[str]) -> None:
    try:
        existing = _read_hosts()
    except FileNotFoundError:
        existing = ''

    cleaned = _clean_hosts_content(existing).rstrip('\n')
    entries = '\n'.join(f'127.0.0.1 {host} {HOSTS_MARKER}' for host in sorted(hosts))
    new_content = f'{cleaned}\n{entries}\n' if cleaned else f'{entries}\n'
    _write_hosts(new_content)


def _apply_hosts_delta(previous_hosts: set[str], updated_hosts: set[str]) -> None:
    """Apply a live host-set change without rewriting retained entries.

    The browser can have active Roblox API requests while Custom FFlags arms.
    Removing and immediately re-adding every managed entry needlessly disrupts
    those requests, so live updates only touch the hosts that actually changed.
    """
    removed_hosts = previous_hosts - updated_hosts
    added_hosts = updated_hosts - previous_hosts
    if not removed_hosts and not added_hosts:
        return
    try:
        existing = _read_hosts()
    except FileNotFoundError:
        existing = ''

    retained_lines: list[str] = []
    for line in existing.splitlines(keepends=True):
        active, marker, suffix = line.partition(HOSTS_MARKER)
        parts = active.split()
        if (
            not marker
            or suffix.strip()
            or '#' in active
            or len(parts) < 2
            or parts[0] != '127.0.0.1'
        ):
            retained_lines.append(line)
            continue
        names = [name for name in parts[1:] if name.lower() not in removed_hosts]
        if len(names) == len(parts) - 1:
            retained_lines.append(line)
        elif names:
            retained_lines.append(f'{parts[0]} {" ".join(names)} {marker}{suffix}')

    content = ''.join(retained_lines)
    entries = _parse_active_loopback_hosts(content)
    lines_to_add = [
        f'127.0.0.1 {host} {HOSTS_MARKER}\n' for host in sorted(added_hosts) if host not in entries
    ]
    if lines_to_add:
        content = content.rstrip('\n') + '\n' + ''.join(lines_to_add)
    _write_hosts(content)


def _parse_active_loopback_hosts(content: str) -> set[str]:
    hosts: set[str] = set()
    for raw_line in content.splitlines():
        active = raw_line.split('#', 1)[0].strip()
        parts = active.split()
        if len(parts) >= 2 and parts[0] == '127.0.0.1':
            hosts.update(part.lower() for part in parts[1:])
    return hosts


def _apply_hosts_or_use_existing_read_only(hosts: set[str]) -> bool:
    """Apply hosts entries, or continue when an immutable hosts file already has them."""
    try:
        _clear_hosts()
        _install_boot_guard()
        _apply_hosts(hosts)
    except OSError as exc:
        if _is_read_only_filesystem_error(exc) and _hosts_file_has_loopback_entries(hosts):
            _log(
                'System hosts file is read-only, but required Fleasion loopback entries '
                'are already present; continuing without managing /etc/hosts'
            )
            return True
        raise
    else:
        return False


def _apply_hosts_delta_or_use_existing_read_only(
    previous_hosts: set[str], updated_hosts: set[str]
) -> bool:
    """Apply a live delta, retaining read-only compatibility from startup."""
    try:
        _install_boot_guard()
        _apply_hosts_delta(previous_hosts, updated_hosts)
    except OSError as exc:
        if _is_read_only_filesystem_error(exc) and _hosts_file_has_loopback_entries(updated_hosts):
            _log(
                'System hosts file is read-only, but required Fleasion loopback entries '
                'are already present; continuing without managing /etc/hosts'
            )
            return True
        raise
    else:
        return False


def _flush_dns() -> None:
    for cmd in (
        ['resolvectl', 'flush-caches'],
        ['systemd-resolve', '--flush-caches'],
        ['service', 'nscd', 'restart'],
    ):
        try:
            result = _run_host_command(cmd, capture_output=True, timeout=5)
        except _COMMAND_ERRORS:
            continue
        if result.returncode == 0:
            _log(f'Flushed DNS with {cmd[0]}')
            return
    _log('DNS flush skipped: no supported command succeeded')


def _run_trust_update(cmd: list[str]) -> tuple[bool, str]:
    try:
        result = _run_host_command(
            cmd,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if result.returncode == 0:
        return True, ''
    return False, (result.stderr or result.stdout or str(result.returncode)).strip()


def _copy_ca(source: Path, target: Path) -> None:
    # Installs exactly the bytes that were validated
    ca_pem = source.read_bytes()
    _validate_fleasion_ca_pem(ca_pem)

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(ca_pem)
    target.chmod(0o644)


def _target_has_ca(source: Path, target: Path) -> bool:
    try:
        return target.read_bytes() == source.read_bytes()
    except OSError:
        return False


def _install_ca_store(
    ca_cert: Path,
    target: Path,
    update_cmd: list[str],
    store_name: str,
) -> tuple[str | None, JsonObject | None]:
    try:
        already_current = _target_has_ca(ca_cert, target)
        if not already_current:
            _copy_ca(ca_cert, target)
    except (OSError, RuntimeError) as exc:
        return None, {'store': store_name, 'error': str(exc)}

    ok, err = _run_trust_update(update_cmd)
    if not ok:
        return None, {'store': store_name, 'error': err}
    suffix = ':already-current' if already_current else ''
    return f'{store_name}{suffix}', None


def _install_system_ca(ca_cert: Path) -> JsonObject:
    """Install Fleasion's CA into common Linux system trust stores."""
    if not ca_cert.is_file():
        return {'ok': False, 'error': f'CA certificate not found: {ca_cert}'}

    stores: list[str] = []
    failures: list[JsonObject] = []
    update_ca_certificates = shutil.which('update-ca-certificates')
    update_ca_trust = shutil.which('update-ca-trust')

    candidates: tuple[tuple[str | None, Path, tuple[str, ...], str], ...] = (
        (update_ca_certificates, SYSTEM_CA_DIRS[0], (), 'update-ca-certificates'),
        (update_ca_trust, SYSTEM_CA_DIRS[1], ('extract',), 'update-ca-trust'),
    )
    for executable, directory, extra_args, store_name in candidates:
        if not executable or not directory.is_dir():
            continue
        installed_store, failure = _install_ca_store(
            ca_cert,
            directory / SYSTEM_CA_NAME,
            [executable, *extra_args],
            store_name,
        )
        if installed_store is not None:
            stores.append(installed_store)
        if failure is not None:
            failures.append(failure)

    if stores:
        store_values: list[JsonValue] = [*stores]
        failure_values: list[JsonValue] = [*failures]
        return {
            'ok': True,
            'stores': store_values,
            'failures': failure_values,
        }
    if failures:
        failure_values = [*failures]
        return {
            'ok': False,
            'failures': failure_values,
            'error': failures[0].get('error'),
        }
    return {'ok': False, 'error': 'no_supported_system_trust_store'}


def _system_ca_is_current(ca_cert: Path) -> bool:
    return any(
        target.is_file() and _target_has_ca(ca_cert, target)
        for target in (
            directory / SYSTEM_CA_NAME for directory in SYSTEM_CA_DIRS if directory.is_dir()
        )
    )


def _ensure_system_ca_for_hosts(
    hosts: set[str], ca_cert: str | None, *, install: bool = False
) -> JsonObject | None:
    """Install/verify system trust when WebKit-visible API hosts are requested."""
    if PROFILE_API_HOST not in hosts:
        return None
    if not ca_cert:
        return {'ok': False, 'error': 'missing_ca_cert_for_profile_api'}
    ca_path = Path(ca_cert)
    if install:
        return _install_system_ca(ca_path)
    if _system_ca_is_current(ca_path):
        stores: list[JsonValue] = ['system-ca:already-current']
        return {'ok': True, 'stores': stores}
    return {'ok': False, 'error': 'system_ca_not_installed'}


def _open_dir_beneath(root: Path, directory: Path) -> int:
    """Open a directory below ``root`` one level at a time."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    fd = os.open(root, flags)
    for name in directory.relative_to(root).parts:
        try:
            next_fd = os.open(name, flags | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
        fd = next_fd
    return fd


def _return_root_owned_to_user(fd: int, uid: int, gid: int) -> bool:
    """Give an open file or directory to the user if root was left owning it."""
    info = os.fstat(fd)
    if info.st_uid not in {0, uid} or (info.st_uid, info.st_gid) == (uid, gid):
        return False

    # Fleasion only ever writes plain files with a single name
    is_plain_file = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not is_plain_file and not stat.S_ISDIR(info.st_mode):
        return False

    os.fchown(fd, uid, gid)
    return True


def _repair_entry_ownership(name: str, dir_fd: int, uid: int, gid: int) -> bool:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        # Nearly every entry is fine already, and this is cheaper than opening it
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if (info.st_uid, info.st_gid) == (uid, gid):
            return False
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        return False

    try:
        return _return_root_owned_to_user(fd, uid, gid)
    except OSError:
        return False
    finally:
        os.close(fd)


def _repair_user_files(config_dir: str | None) -> None:
    """Return what running Fleasion as root left behind to the invoking user."""
    uid = _pkexec_uid()
    if uid is None or not config_dir:
        return
    try:
        gid = _pwd_entry(uid).pw_gid
    except KeyError as exc:
        _log(f'Skipped ownership repair: {exc}')
        return
    _repair_config_ownership(Path(config_dir), uid, gid)
    _repair_sober_cert_ownership(uid, gid)


def _repair_config_ownership(config_dir: Path, uid: int, gid: int) -> None:
    """Return stale root-owned Fleasion config files to the interactive user."""
    if uid <= 0 or gid < 0:
        return
    try:
        user_home = Path(_pwd_entry(uid).pw_dir).resolve()
        config_resolved = config_dir.resolve()
    except (KeyError, OSError, RuntimeError) as exc:
        _log(f'Skipped config ownership repair: {exc}')
        return

    if (
        user_home == Path('/')
        or config_resolved.name != CONFIG_DIR_NAME
        or user_home not in config_resolved.parents
    ):
        _log(f'Skipped ownership repair of a folder that is not the config: {config_resolved}')
        return

    try:
        config_fd = _open_dir_beneath(user_home, config_resolved)
    except OSError as exc:
        _log(f'Could not scan config ownership: {exc}')
        return

    repaired = 0
    try:
        repaired += _return_root_owned_to_user(config_fd, uid, gid)
        for _path, directories, files, dir_fd in os.fwalk('.', dir_fd=config_fd):
            for name in (*directories, *files):
                repaired += _repair_entry_ownership(name, dir_fd, uid, gid)
    except OSError as exc:
        _log(f'Could not scan config ownership: {exc}')
    finally:
        os.close(config_fd)
    if repaired:
        _log(f'Repaired ownership for {repaired} Fleasion config paths')


def _repair_sober_cert_ownership(uid: int, gid: int) -> None:
    """Return Sober cert bundle paths to the interactive user if needed."""
    if uid <= 0 or gid < 0:
        return
    try:
        user_home = Path(_pwd_entry(uid).pw_dir).resolve()
    except (KeyError, OSError, RuntimeError) as exc:
        _log(f'Skipped Sober cert ownership repair: {exc}')
        return

    sober_data = user_home / '.var' / 'app' / 'org.vinegarhq.Sober' / 'data' / 'sober'
    candidates: list[Path] = []
    for resource_dir in (sober_data / 'asset_overlay', sober_data / 'exe'):
        candidates.extend((resource_dir, resource_dir / 'ssl', resource_dir / 'ssl' / 'cacert.pem'))

    repaired = 0
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if user_home == Path('/') or user_home not in resolved.parents:
            continue

        try:
            parent_fd = _open_dir_beneath(user_home, resolved.parent)
        except OSError:
            continue
        try:
            repaired += _repair_entry_ownership(resolved.name, parent_fd, uid, gid)
        finally:
            os.close(parent_fd)
    if repaired:
        _log(f'Repaired ownership for {repaired} Sober cert paths')


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(BUFFER_SIZE):
            writer.write(data)
            await writer.drain()
    except OSError:
        return
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await writer.wait_closed()


async def _relay_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    backend_host: str,
    backend_port: int,
) -> None:
    try:
        backend_reader, backend_writer = await asyncio.open_connection(backend_host, backend_port)
    except OSError:
        client_writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await client_writer.wait_closed()
        return

    await asyncio.gather(
        _pipe(client_reader, backend_writer),
        _pipe(backend_reader, client_writer),
    )


def _remove_runtime_marker(marker: Path, uid: int, gid: int) -> None:
    with _acting_as_user(uid, gid):
        marker.unlink(missing_ok=True)


def _runtime_stop_requested(stop_file: Path) -> bool:
    return stop_file.exists()


def _apply_live_hosts_update(
    current_hosts: set[str],
    updated_hosts: set[str],
    ca_cert: str | None,
    *,
    require_system_ca: bool,
) -> bool | None:
    update_ca_details = _ensure_system_ca_for_hosts(updated_hosts, ca_cert, install=False)
    if update_ca_details is not None and not update_ca_details.get('ok'):
        error = update_ca_details.get('error') or update_ca_details
        if require_system_ca:
            _log(f'Skipped Linux hosts update because system trust-store install failed: {error}')
            return None
        _log(f'Continuing Linux hosts update without confirmed system trust-store install: {error}')
    read_only_hosts_mode = _apply_hosts_delta_or_use_existing_read_only(
        current_hosts, updated_hosts
    )
    _flush_dns()
    _log(f'Applied live hosts update: {", ".join(sorted(updated_hosts))}')
    return read_only_hosts_mode


def _poll_live_hosts_update(
    hosts_file: Path,
    previous_mtime_ns: int | None,
    current_hosts: set[str],
    read_only_hosts_mode: bool,
    ca_cert: str | None,
    *,
    require_system_ca: bool,
) -> tuple[int | None, set[str], bool]:
    next_mtime_ns = previous_mtime_ns
    try:
        next_mtime_ns = hosts_file.stat().st_mtime_ns
        if next_mtime_ns == previous_mtime_ns:
            return next_mtime_ns, current_hosts, read_only_hosts_mode
        updated_hosts = _read_hosts_update(hosts_file)
        if updated_hosts == current_hosts:
            return next_mtime_ns, current_hosts, read_only_hosts_mode
        updated_read_only_mode = _apply_live_hosts_update(
            current_hosts,
            updated_hosts,
            ca_cert,
            require_system_ca=require_system_ca,
        )
    except FileNotFoundError:
        return next_mtime_ns, current_hosts, read_only_hosts_mode
    except (OSError, RuntimeError, TypeError, UnicodeError, ValueError) as exc:
        _log(f'Ignored invalid Linux helper hosts update: {exc}')
        return next_mtime_ns, current_hosts, read_only_hosts_mode

    if updated_read_only_mode is None:
        return next_mtime_ns, current_hosts, read_only_hosts_mode
    return next_mtime_ns, set(updated_hosts), updated_read_only_mode


async def _serve(args: _RuntimeArgs) -> int:
    owner_uid, owner_gid = _validate_runtime_args(args)
    hosts = _validate_hosts(
        {host.strip().lower() for host in args.hosts.split(',') if host.strip()}
    )

    stop_file = Path(args.stop_file)
    ready_file = Path(args.ready_file)

    # The password prompt can be answered long after Fleasion gave up on it
    if _runtime_stop_requested(stop_file):
        _log('Stopped before it started')
        return 0
    _remove_runtime_marker(ready_file, owner_uid, owner_gid)

    system_ca_details = _ensure_system_ca_for_hosts(hosts, args.ca_cert, install=False)
    if system_ca_details is not None:
        details = system_ca_details
        if details.get('ok'):
            stores = ', '.join(_string_list(details.get('stores')))
            _log(f'Linux system trust store ready{f" ({stores})" if stores else ""}')
        else:
            error = details.get('error') or details
            _log(f'Linux system trust-store install skipped/failed: {error}')
            if args.require_system_ca:
                msg = f'Linux system trust-store install failed: {error}'
                raise RuntimeError(msg)
    elif args.require_system_ca:
        msg = 'Linux system trust-store install failed: missing CA certificate'
        raise RuntimeError(msg)

    # Server.wait_closed() includes existing connections. Roblox can hold TLS
    # keep-alive sockets open indefinitely, so track sessions for deterministic
    # teardown instead of letting them delay hosts cleanup and GUI exit.
    active_relays: set[asyncio.Task[None]] = set()

    async def serve_relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            active_relays.add(task)
        try:
            await _relay_client(reader, writer, args.backend_host, args.backend_port)
        finally:
            if task is not None:
                active_relays.discard(task)

    server = await asyncio.start_server(serve_relay, args.listen_host, args.listen_port)
    sockets = ', '.join(str(sock.getsockname()) for sock in (server.sockets or ()))
    _log(f'Listening on {sockets}; relaying to {args.backend_host}:{args.backend_port}')

    args.owns_hosts_entries = True
    read_only_hosts_mode = _apply_hosts_or_use_existing_read_only(hosts)
    _flush_dns()
    ready_payload: JsonObject = {
        'ok': True,
        'pid': os.getpid(),
        'read_only_hosts_mode': read_only_hosts_mode,
    }
    if system_ca_details is not None:
        ready_payload['system_ca'] = system_ca_details
    _safe_write_user_file(ready_file, json.dumps(ready_payload), owner_uid, owner_gid)
    _log(f'Applied {len(hosts)} hosts entries')

    current_hosts: set[str] = set(hosts)
    hosts_file = Path(args.hosts_file) if args.hosts_file else None
    hosts_file_mtime_ns: int | None = None

    try:
        while (
            not args.shutdown_requested()
            and not _runtime_stop_requested(stop_file)
            and _parent_alive(args.parent_pid, args.parent_start_time)
        ):
            if hosts_file is not None:
                hosts_file_mtime_ns, current_hosts, read_only_hosts_mode = _poll_live_hosts_update(
                    hosts_file,
                    hosts_file_mtime_ns,
                    current_hosts,
                    read_only_hosts_mode,
                    args.ca_cert,
                    require_system_ca=args.require_system_ca,
                )
            await asyncio.sleep(0.5)
    finally:
        server.close()
        # Closing the listening socket does not terminate active relays.
        # Cancel them first so persistent client sessions cannot pin shutdown.
        for task in tuple(active_relays):
            task.cancel()
        if active_relays:
            await asyncio.gather(*active_relays, return_exceptions=True)
        await server.wait_closed()
        if not read_only_hosts_mode:
            _clear_hosts()
        _flush_dns()
        if not read_only_hosts_mode:
            _remove_boot_guard()
        for marker in (ready_file, stop_file):
            _remove_runtime_marker(marker, owner_uid, owner_gid)
        _log('Cleaned hosts entries and stopped')

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Fleasion privileged Linux proxy helper', allow_abbrev=False
    )
    parser.add_argument('--install-system-ca', action='store_true')
    parser.add_argument('--install-privileged-helper', action='store_true')
    parser.add_argument('--cleanup-hosts', action='store_true')
    parser.add_argument('--source-helper')
    parser.add_argument('--source-helper-needs-dispatch-flag', action='store_true')
    parser.add_argument('--enable-promptless', action='store_true')
    parser.add_argument('--require-system-ca', action='store_true')
    parser.add_argument('--ca-cert')
    parser.add_argument('--backend-host', default='127.0.0.1')
    parser.add_argument('--backend-port', type=int)
    parser.add_argument('--listen-host', default='127.0.0.1')
    parser.add_argument('--listen-port', type=int, default=443)
    parser.add_argument('--hosts')
    parser.add_argument('--stop-file')
    parser.add_argument('--ready-file')
    parser.add_argument('--hosts-file')
    parser.add_argument('--config-dir')
    parser.add_argument('--owner-uid', type=int)
    parser.add_argument('--owner-gid', type=int)
    parser.add_argument('--parent-pid', type=int, default=0)
    parser.add_argument('--parent-start-time')
    args = parser.parse_args(namespace=_ParsedArgs())

    # Each mode runs on its own and is named first
    selected_modes = [
        flag
        for flag, selected in (
            ('--install-privileged-helper', args.install_privileged_helper),
            ('--install-system-ca', args.install_system_ca),
            ('--cleanup-hosts', args.cleanup_hosts),
        )
        if selected
    ]
    if selected_modes and sys.argv[1:2] != selected_modes:
        parser.error(f'{selected_modes[0]} has to be used on its own')

    if hasattr(os, 'geteuid') and os.geteuid() != 0:
        msg = 'Fleasion Linux proxy helper must run as root'
        raise SystemExit(msg)

    if args.cleanup_hosts:
        try:
            _clear_hosts()
            _flush_dns()
            _remove_boot_guard()
        except Exception as exc:
            _log(f'One-shot hosts cleanup failed: {exc}')
            raise SystemExit(1) from exc
        _log('One-shot hosts cleanup completed')
        return

    if args.install_privileged_helper:
        _repair_user_files(args.config_dir)
        details = _install_privileged_helper(
            args.source_helper,
            enable_promptless=args.enable_promptless,
            source_helper_needs_dispatch_flag=args.source_helper_needs_dispatch_flag,
            ca_cert=args.ca_cert,
        )
        print(json.dumps(details), flush=True)
        raise SystemExit(0 if details.get('ok') else 1)

    if args.install_system_ca:
        try:
            ca_cert = _validate_install_system_ca_args(args.ca_cert)
        except (OSError, RuntimeError, ValueError) as exc:
            print(json.dumps({'ok': False, 'error': str(exc)}), flush=True)
            raise SystemExit(1) from None
        details = _install_system_ca(ca_cert)
        print(json.dumps(details), flush=True)
        raise SystemExit(0 if details.get('ok') else 1)

    if (
        args.backend_port is None  # ruff: ignore[too-many-boolean-expressions]
        or args.hosts is None
        or args.stop_file is None
        or args.ready_file is None
        or args.config_dir is None
        or args.owner_uid is None
        or args.owner_gid is None
    ):
        msg = 'missing required proxy helper arguments'
        raise SystemExit(msg)

    runtime_args = _RuntimeArgs(
        owner_uid=args.owner_uid,
        owner_gid=args.owner_gid,
        backend_host=args.backend_host,
        backend_port=args.backend_port,
        listen_host=args.listen_host,
        listen_port=args.listen_port,
        config_dir=args.config_dir,
        ready_file=args.ready_file,
        stop_file=args.stop_file,
        hosts_file=args.hosts_file,
        ca_cert=args.ca_cert,
        hosts=args.hosts,
        require_system_ca=args.require_system_ca,
        parent_pid=args.parent_pid,
        parent_start_time=args.parent_start_time,
        shutdown_requested=lambda: False,
    )

    try:
        owner_uid, owner_gid = _validate_runtime_args(runtime_args)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from None

    shutting_down = False

    def _handle_signal(_signum: int, _frame: FrameType | None) -> None:
        nonlocal shutting_down
        shutting_down = True

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    runtime_args.shutdown_requested = lambda: shutting_down

    try:
        raise SystemExit(asyncio.run(_serve(runtime_args)))
    except (OSError, RuntimeError, ValueError) as exc:
        if args.ready_file:
            ready_file = Path(args.ready_file)
            with contextlib.suppress(OSError):
                _safe_write_user_file(
                    ready_file,
                    json.dumps(_host_failure_payload(runtime_args, exc)),
                    owner_uid,
                    owner_gid,
                )
        if not shutting_down:
            _log(f'Helper failed: {exc}')
        # Before that, the entries belong to another Fleasion that is still running
        if runtime_args.owns_hosts_entries:
            with contextlib.suppress(OSError):
                _clear_hosts()
                _flush_dns()
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
