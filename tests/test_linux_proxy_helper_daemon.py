import asyncio
import errno
import hashlib
import json
import os
import subprocess
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Never, cast

import pytest

pytest.importorskip('pwd', reason='Linux helper tests require the POSIX pwd module')


from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from fleasion import linux_proxy_helper_daemon as daemon

type JsonObject = dict[str, object]


def _noop(*_args: object, **_kwargs: object) -> None:
    return None


def _systemctl_path(name: str) -> str | None:
    return '/usr/bin/systemctl' if name == 'systemctl' else None


def _boot_guard_command() -> str:
    callback = cast('Callable[[], str]', daemon.__dict__['_boot_guard_command'])
    return callback()


def _clean_hosts_content(content: str) -> str:
    callback = cast('Callable[[str], str]', daemon.__dict__['_clean_hosts_content'])
    return callback(content)


def _install_boot_guard() -> bool:
    callback = cast('Callable[[], bool]', daemon.__dict__['_install_boot_guard'])
    return callback()


def _remove_boot_guard() -> bool:
    callback = cast('Callable[[], bool]', daemon.__dict__['_remove_boot_guard'])
    return callback()


def _install_privileged_helper(
    source_helper: str | None, *, ca_cert: str | None = None
) -> JsonObject:
    callback = cast('Callable[..., JsonObject]', daemon.__dict__['_install_privileged_helper'])
    return callback(source_helper, ca_cert=ca_cert)


def _validate_fleasion_ca_certificate(path: Path) -> None:
    callback = cast('Callable[[Path], None]', daemon.__dict__['_validate_fleasion_ca_certificate'])
    callback(path)


def _install_system_ca(path: Path) -> JsonObject:
    callback = cast('Callable[[Path], JsonObject]', daemon.__dict__['_install_system_ca'])
    return callback(path)


def _read_hosts_update(path: Path) -> set[str]:
    callback = cast('Callable[[Path], set[str]]', daemon.__dict__['_read_hosts_update'])
    return callback(path)


def _apply_hosts_or_use_existing_read_only(hosts: set[str]) -> bool:
    callback = cast(
        'Callable[[set[str]], bool]',
        daemon.__dict__['_apply_hosts_or_use_existing_read_only'],
    )
    return callback(hosts)


def _apply_hosts_delta(previous_hosts: set[str], updated_hosts: set[str]) -> None:
    callback = cast(
        'Callable[[set[str], set[str]], None]',
        daemon.__dict__['_apply_hosts_delta'],
    )
    callback(previous_hosts, updated_hosts)


def _host_failure_payload(args: object, error: BaseException) -> JsonObject:
    callback = cast(
        'Callable[[object, BaseException], JsonObject]',
        daemon.__dict__['_host_failure_payload'],
    )
    return callback(args, error)


def _parent_alive(pid: int, expected_start_time: str | None = None) -> bool:
    callback = cast(
        'Callable[[int, str | None], bool]',
        daemon.__dict__['_parent_alive'],
    )
    return callback(pid, expected_start_time)


async def _serve(args: object) -> int:
    callback = cast('Callable[[object], Awaitable[int]]', daemon.__dict__['_serve'])
    return await callback(args)


def _repair_sober_cert_ownership(uid: int, gid: int) -> None:
    callback = cast(
        'Callable[[int, int], None]',
        daemon.__dict__['_repair_sober_cert_ownership'],
    )
    callback(uid, gid)


def _validate_ca_arg_for(expected: Path) -> Callable[[object], Path | None]:
    def validate(value: object) -> Path | None:
        return expected if value == str(expected) else None

    return validate


def _install_ca_success(expected: Path) -> Callable[[Path], JsonObject]:
    def install(path: Path) -> JsonObject:
        return {'ok': path == expected, 'stores': ['update-ca-certificates']}

    return install


def _install_ca_unsupported(_path: Path) -> JsonObject:
    return {'ok': False, 'error': 'no_supported_system_trust_store'}


def _process_state(state: str, start_time: str) -> Callable[[int], tuple[str, str]]:
    def read(_pid: int) -> tuple[str, str]:
        return state, start_time

    return read


def _make_ca_pem(
    common_name: str = 'Fleasion Proxy CA',
    organization: str = 'Fleasion',
    *,
    is_ca: bool = True,
    can_sign: bool = True,
) -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=can_sign,
                crl_sign=can_sign,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


def test_boot_guard_command_removes_only_fleasion_hosts_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = tmp_path / 'hosts'
    unit = tmp_path / 'fleasion-hosts-restore.service'
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    fake_systemctl = fake_bin / 'systemctl'
    fake_systemctl.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    fake_systemctl.chmod(0o755)
    hosts.write_text(
        '127.0.0.1 localhost\n'
        f'127.0.0.1 assetdelivery.roblox.com {daemon.HOSTS_MARKER}\n'
        '203.0.113.10 example.test\n',
        encoding='utf-8',
    )
    monkeypatch.setattr(daemon, 'HOSTS_FILE', hosts)
    monkeypatch.setattr(daemon, 'BOOT_GUARD_PATH', unit)
    monkeypatch.setenv('PATH', f'{fake_bin}:{daemon.os.environ.get("PATH", "")}')

    subprocess.run(
        ['/bin/sh', '-c', _boot_guard_command()],
        check=True,
        timeout=10,
    )

    assert hosts.read_text(encoding='utf-8') == ('127.0.0.1 localhost\n203.0.113.10 example.test\n')
    assert not unit.exists()


@pytest.mark.parametrize('broken_command', ['mktemp', 'sed', 'grep'])
def test_boot_guard_command_never_empties_the_hosts_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken_command: str
) -> None:
    hosts = tmp_path / 'hosts'
    unit = tmp_path / 'fleasion-hosts-restore.service'
    unit.touch()
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    for name, status in (('systemctl', 0), (broken_command, 2)):
        command = fake_bin / name
        command.write_text(f'#!/bin/sh\nexit {status}\n', encoding='utf-8')
        command.chmod(0o755)
    hosts.write_text('127.0.0.1 localhost\n', encoding='utf-8')
    monkeypatch.setattr(daemon, 'HOSTS_FILE', hosts)
    monkeypatch.setattr(daemon, 'BOOT_GUARD_PATH', unit)
    monkeypatch.setenv('PATH', f'{fake_bin}:{daemon.os.environ.get("PATH", "")}')

    cleaned = subprocess.run(['/bin/sh', '-c', _boot_guard_command()], check=False, timeout=10)

    assert hosts.read_text(encoding='utf-8') == '127.0.0.1 localhost\n'
    # A cleanup that failed is tried again on the next boot
    assert unit.exists() == (cleaned.returncode != 0)


def test_clean_hosts_content_removes_fleasion_marker_and_target_loopbacks() -> None:
    content = (
        '127.0.0.1 localhost\n'
        f'127.0.0.1 assetdelivery.roblox.com {daemon.HOSTS_MARKER}\n'
        '127.0.0.1 gamejoin.roblox.com\n'
        '127.0.0.1 unrelated.example\n'
    )

    assert _clean_hosts_content(content) == ('127.0.0.1 localhost\n127.0.0.1 unrelated.example\n')


def test_install_boot_guard_writes_and_enables_systemd_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unit = tmp_path / 'systemd' / 'fleasion-hosts-restore.service'
    unit.parent.mkdir()
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = ''
        stderr = ''

    def fake_run(args: list[str], **_kwargs: object) -> Result:
        calls.append(args)
        return Result()

    monkeypatch.setattr(daemon, 'BOOT_GUARD_PATH', unit)
    monkeypatch.setattr(daemon.shutil, 'which', _systemctl_path)
    monkeypatch.setattr(daemon.subprocess, 'run', fake_run)

    assert _install_boot_guard()

    unit_text = unit.read_text(encoding='utf-8')
    assert 'Restore /etc/hosts after an unclean Fleasion proxy shutdown' in unit_text
    assert daemon.HOSTS_MARKER in unit_text
    assert calls == [
        ['/usr/bin/systemctl', 'daemon-reload'],
        ['/usr/bin/systemctl', 'enable', daemon.BOOT_GUARD_SERVICE],
    ]


def test_remove_boot_guard_disables_deletes_and_reloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unit = tmp_path / 'systemd' / 'fleasion-hosts-restore.service'
    unit.parent.mkdir()
    unit.write_text('unit', encoding='utf-8')
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = ''
        stderr = ''

    def fake_run(args: list[str], **_kwargs: object) -> Result:
        calls.append(args)
        return Result()

    monkeypatch.setattr(daemon, 'BOOT_GUARD_PATH', unit)
    monkeypatch.setattr(daemon.shutil, 'which', _systemctl_path)
    monkeypatch.setattr(daemon.subprocess, 'run', fake_run)

    assert _remove_boot_guard()

    assert not unit.exists()
    assert calls == [
        ['/usr/bin/systemctl', 'disable', daemon.BOOT_GUARD_SERVICE],
        ['/usr/bin/systemctl', 'daemon-reload'],
    ]


def test_install_privileged_helper_writes_current_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / 'linux_proxy_helper_daemon.py'
    source.write_text('print("helper")\n', encoding='utf-8')
    install_root = tmp_path / 'usr' / 'local' / 'libexec'
    policy_root = tmp_path / 'polkit'
    legacy_policy_root = tmp_path / 'legacy-polkit'

    monkeypatch.setattr(
        daemon, 'INSTALLED_HELPER_PATH', install_root / 'fleasion-linux-proxy-helper'
    )
    monkeypatch.setattr(
        daemon, 'INSTALLED_HELPER_SCRIPT_PATH', install_root / 'fleasion-linux-proxy-helper.py'
    )
    monkeypatch.setattr(
        daemon,
        'INSTALLED_HELPER_METADATA_PATH',
        install_root / 'fleasion-linux-proxy-helper.metadata.json',
    )
    monkeypatch.setattr(
        daemon, 'POLKIT_POLICY_PATH', policy_root / 'com.fleasion.proxy-helper.policy'
    )
    monkeypatch.setattr(
        daemon, 'LEGACY_POLKIT_POLICY_PATH', legacy_policy_root / 'com.fleasion.proxy-helper.policy'
    )
    monkeypatch.setattr(daemon.os, 'chown', _noop)

    details = _install_privileged_helper(str(source))

    metadata = json.loads(daemon.INSTALLED_HELPER_METADATA_PATH.read_text(encoding='utf-8'))
    assert details['ok'] is True
    assert details['helper_metadata'] == metadata
    assert metadata == {
        'metadata_version': daemon.HELPER_METADATA_VERSION,
        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'source_helper_needs_dispatch_flag': False,
    }


def test_install_privileged_helper_can_install_system_ca_in_same_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / 'linux_proxy_helper_daemon.py'
    source.write_text('print("helper")\n', encoding='utf-8')
    ca = tmp_path / 'home' / '.config' / daemon.CONFIG_DIR_NAME / 'proxy_ca' / 'ca.crt'
    ca.parent.mkdir(parents=True)
    ca.write_text('ca', encoding='utf-8')
    install_root = tmp_path / 'usr' / 'local' / 'libexec'
    policy_root = tmp_path / 'polkit'
    legacy_policy_root = tmp_path / 'legacy-polkit'

    monkeypatch.setattr(
        daemon, 'INSTALLED_HELPER_PATH', install_root / 'fleasion-linux-proxy-helper'
    )
    monkeypatch.setattr(
        daemon, 'INSTALLED_HELPER_SCRIPT_PATH', install_root / 'fleasion-linux-proxy-helper.py'
    )
    monkeypatch.setattr(
        daemon,
        'INSTALLED_HELPER_METADATA_PATH',
        install_root / 'fleasion-linux-proxy-helper.metadata.json',
    )
    monkeypatch.setattr(
        daemon, 'POLKIT_POLICY_PATH', policy_root / 'com.fleasion.proxy-helper.policy'
    )
    monkeypatch.setattr(
        daemon, 'LEGACY_POLKIT_POLICY_PATH', legacy_policy_root / 'com.fleasion.proxy-helper.policy'
    )
    monkeypatch.setattr(daemon.os, 'chown', _noop)
    monkeypatch.setattr(daemon, '_validate_install_system_ca_args', _validate_ca_arg_for(ca))
    monkeypatch.setattr(
        daemon,
        '_install_system_ca',
        _install_ca_success(ca),
    )

    details = _install_privileged_helper(str(source), ca_cert=str(ca))

    assert details['ok'] is True
    assert details['system_ca'] == {'ok': True, 'stores': ['update-ca-certificates']}


def test_install_privileged_helper_allows_unsupported_system_ca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / 'linux_proxy_helper_daemon.py'
    source.write_text('print("helper")\n', encoding='utf-8')
    ca = tmp_path / 'home' / '.config' / daemon.CONFIG_DIR_NAME / 'proxy_ca' / 'ca.crt'
    ca.parent.mkdir(parents=True)
    ca.write_text('ca', encoding='utf-8')
    install_root = tmp_path / 'usr' / 'local' / 'libexec'
    policy_root = tmp_path / 'polkit'
    legacy_policy_root = tmp_path / 'legacy-polkit'

    monkeypatch.setattr(
        daemon, 'INSTALLED_HELPER_PATH', install_root / 'fleasion-linux-proxy-helper'
    )
    monkeypatch.setattr(
        daemon, 'INSTALLED_HELPER_SCRIPT_PATH', install_root / 'fleasion-linux-proxy-helper.py'
    )
    monkeypatch.setattr(
        daemon,
        'INSTALLED_HELPER_METADATA_PATH',
        install_root / 'fleasion-linux-proxy-helper.metadata.json',
    )
    monkeypatch.setattr(
        daemon, 'POLKIT_POLICY_PATH', policy_root / 'com.fleasion.proxy-helper.policy'
    )
    monkeypatch.setattr(
        daemon, 'LEGACY_POLKIT_POLICY_PATH', legacy_policy_root / 'com.fleasion.proxy-helper.policy'
    )
    monkeypatch.setattr(daemon.os, 'chown', _noop)
    monkeypatch.setattr(daemon, '_validate_install_system_ca_args', _validate_ca_arg_for(ca))
    monkeypatch.setattr(
        daemon,
        '_install_system_ca',
        _install_ca_unsupported,
    )

    details = _install_privileged_helper(str(source), ca_cert=str(ca))

    assert details['ok'] is True
    assert details['system_ca'] == {'ok': False, 'error': 'no_supported_system_trust_store'}


def test_validate_fleasion_ca_certificate_accepts_fleasion_ca(tmp_path: Path) -> None:
    ca = tmp_path / 'ca.crt'
    ca.write_bytes(_make_ca_pem())

    _validate_fleasion_ca_certificate(ca)


def test_validate_fleasion_ca_certificate_rejects_non_fleasion_subject(tmp_path: Path) -> None:
    ca = tmp_path / 'ca.crt'
    ca.write_bytes(_make_ca_pem(common_name='Other CA', organization='Other'))

    try:
        _validate_fleasion_ca_certificate(ca)
    except RuntimeError as exc:
        assert 'not Fleasion Proxy CA' in str(exc)
    else:
        msg = 'expected non-Fleasion CA rejection'
        raise AssertionError(msg)


def test_validate_fleasion_ca_certificate_rejects_non_ca(tmp_path: Path) -> None:
    ca = tmp_path / 'ca.crt'
    ca.write_bytes(_make_ca_pem(is_ca=False))

    try:
        _validate_fleasion_ca_certificate(ca)
    except RuntimeError as exc:
        assert 'not marked as a certificate authority' in str(exc)
    else:
        msg = 'expected non-CA rejection'
        raise AssertionError(msg)


def test_only_a_fleasion_ca_is_copied_into_the_trust_store(tmp_path: Path) -> None:
    ca = tmp_path / 'ca.crt'
    target = tmp_path / 'store' / 'fleasion.crt'
    copy_ca = cast('Callable[[Path, Path], None]', vars(daemon)['_copy_ca'])

    ca.write_bytes(_make_ca_pem(common_name='Other CA', organization='Other'))
    with pytest.raises(RuntimeError, match='not Fleasion Proxy CA'):
        copy_ca(ca, target)
    assert not target.exists()

    ca.write_bytes(_make_ca_pem())
    copy_ca(ca, target)
    assert target.read_bytes() == ca.read_bytes()


def test_install_system_ca_refreshes_trust_when_target_is_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca = tmp_path / 'ca.crt'
    ca.write_bytes(b'current')
    ca_dir = tmp_path / 'ca-certificates'
    rpm_dir = tmp_path / 'anchors'
    ca_dir.mkdir()
    rpm_dir.mkdir()
    (ca_dir / daemon.SYSTEM_CA_NAME).write_bytes(b'current')
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = ''
        stderr = ''

    def fake_which(name: str) -> str | None:
        if name == 'update-ca-certificates':
            return '/usr/sbin/update-ca-certificates'
        return None

    def fake_run(args: list[str], **_kwargs: object) -> Result:
        calls.append(args)
        return Result()

    monkeypatch.setattr(daemon, 'SYSTEM_CA_DIRS', (ca_dir, rpm_dir))
    monkeypatch.setattr(daemon.shutil, 'which', fake_which)
    monkeypatch.setattr(daemon.subprocess, 'run', fake_run)

    assert _install_system_ca(ca) == {
        'ok': True,
        'stores': ['update-ca-certificates:already-current'],
        'failures': [],
    }
    assert calls == [['/usr/sbin/update-ca-certificates']]


def test_read_hosts_update_rejects_non_allowlisted_hosts(tmp_path: Path) -> None:
    hosts_file = tmp_path / 'hosts.json'
    hosts_file.write_text('{"hosts":["assetdelivery.roblox.com","example.com"]}', encoding='utf-8')

    try:
        _read_hosts_update(hosts_file)
    except RuntimeError as exc:
        assert 'unsupported hosts requested: example.com' in str(exc)
    else:
        msg = 'expected invalid hosts update failure'
        raise AssertionError(msg)


def test_read_hosts_update_accepts_allowlisted_hosts(tmp_path: Path) -> None:
    hosts_file = tmp_path / 'hosts.json'
    hosts_file.write_text('{"hosts":["apis.roblox.com","gamejoin.roblox.com"]}', encoding='utf-8')

    assert _read_hosts_update(hosts_file) == {'apis.roblox.com', 'gamejoin.roblox.com'}


def test_apply_hosts_continues_when_read_only_hosts_already_has_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text(
        '127.0.0.1 assetdelivery.roblox.com\n127.0.0.1 gamejoin.roblox.com\n',
        encoding='utf-8',
    )

    def fail_apply(_hosts: object) -> Never:
        raise OSError(errno.EROFS, 'Read-only file system', str(hosts_file))

    monkeypatch.setattr(daemon, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(daemon, '_clear_hosts', _noop)
    monkeypatch.setattr(daemon, '_install_boot_guard', lambda: False)
    monkeypatch.setattr(daemon, '_apply_hosts', fail_apply)

    assert (
        _apply_hosts_or_use_existing_read_only(
            {
                'assetdelivery.roblox.com',
                'gamejoin.roblox.com',
            }
        )
        is True
    )


def test_apply_hosts_raises_when_read_only_hosts_is_missing_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text('127.0.0.1 assetdelivery.roblox.com\n', encoding='utf-8')

    def fail_apply(_hosts: object) -> Never:
        raise OSError(errno.EROFS, 'Read-only file system', str(hosts_file))

    monkeypatch.setattr(daemon, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(daemon, '_clear_hosts', _noop)
    monkeypatch.setattr(daemon, '_install_boot_guard', lambda: False)
    monkeypatch.setattr(daemon, '_apply_hosts', fail_apply)

    try:
        _apply_hosts_or_use_existing_read_only(
            {
                'assetdelivery.roblox.com',
                'gamejoin.roblox.com',
            }
        )
    except OSError as exc:
        assert exc.errno == errno.EROFS
    else:
        msg = 'expected read-only hosts failure when mappings are missing'
        raise AssertionError(msg)


def test_apply_hosts_delta_preserves_retained_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    retained = 'apis.roblox.com'
    added = 'clientsettings.roblox.com'
    hosts_file.write_text(
        '127.0.0.1 apis.roblox.com # Fleasion proxy entry\n'
        '127.0.0.1 gamejoin.roblox.com # Fleasion proxy entry\n',
        encoding='utf-8',
    )
    monkeypatch.setattr(daemon, 'HOSTS_FILE', hosts_file)

    _apply_hosts_delta(
        {retained, 'gamejoin.roblox.com'},
        {retained, added},
    )

    assert hosts_file.read_text(encoding='utf-8') == (
        '127.0.0.1 apis.roblox.com # Fleasion proxy entry\n'
        '127.0.0.1 clientsettings.roblox.com # Fleasion proxy entry\n'
    )


def test_host_failure_payload_marks_read_only_hosts_error(monkeypatch: pytest.MonkeyPatch) -> None:
    args = SimpleNamespace(hosts='gamejoin.roblox.com,assetdelivery.roblox.com')
    error = OSError(errno.EROFS, 'Read-only file system', '/etc/hosts')
    monkeypatch.setattr(daemon, '_system_hosts_path_is_read_only', lambda: True)

    payload = _host_failure_payload(args, error)

    assert payload['ok'] is False
    assert payload['code'] == 'linux_hosts_read_only'
    assert payload['system_read_only'] is True
    assert payload['hosts_path'] == str(daemon.HOSTS_FILE)
    assert payload['hosts'] == ['assetdelivery.roblox.com', 'gamejoin.roblox.com']


def test_parent_alive_rejects_linux_zombie_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon.sys, 'platform', 'linux')
    monkeypatch.setattr(daemon, '_linux_process_state_and_start_time', _process_state('Z', '12345'))

    assert _parent_alive(1234, '12345') is False


def test_parent_alive_rejects_reused_linux_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon.sys, 'platform', 'linux')
    monkeypatch.setattr(daemon, '_linux_process_state_and_start_time', _process_state('S', '99999'))

    assert _parent_alive(1234, '12345') is False


def test_parent_alive_accepts_matching_linux_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon.sys, 'platform', 'linux')
    monkeypatch.setattr(daemon, '_linux_process_state_and_start_time', _process_state('S', '12345'))

    assert _parent_alive(1234, '12345') is True


def test_serve_requires_system_ca_before_applying_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_calls: list[set[str]] = []
    home = tmp_path / 'home'
    config_dir = home / '.config' / 'Fleasion'
    ca = config_dir / 'proxy_ca' / 'ca.crt'
    ca.parent.mkdir(parents=True)
    ca.write_text('ca', encoding='utf-8')

    def system_ca_is_current(_path: Path) -> bool:
        return False

    def apply_hosts(hosts: set[str]) -> None:
        hosts_calls.append(hosts)

    def getpwuid(_uid: int) -> SimpleNamespace:
        return SimpleNamespace(pw_dir=str(home), pw_gid=1000)

    monkeypatch.setattr(daemon, '_repair_config_ownership', _noop)
    monkeypatch.setattr(daemon, '_repair_sober_cert_ownership', _noop)
    monkeypatch.setattr(daemon, '_system_ca_is_current', system_ca_is_current)
    monkeypatch.setattr(daemon, '_apply_hosts', apply_hosts)
    monkeypatch.setattr(daemon.pwd, 'getpwuid', getpwuid)

    args = SimpleNamespace(
        hosts='apis.roblox.com',
        stop_file=str(config_dir / daemon.HELPER_STOP_NAME),
        ready_file=str(config_dir / daemon.HELPER_READY_NAME),
        hosts_file=str(config_dir / daemon.HELPER_HOSTS_NAME),
        config_dir=str(config_dir),
        owner_uid=1000,
        owner_gid=1000,
        ca_cert=str(ca),
        require_system_ca=True,
        backend_host='127.0.0.1',
        backend_port=daemon.BACKEND_PORT,
        listen_host='127.0.0.1',
        listen_port=daemon.PROXY_PORT,
        parent_pid=0,
        parent_start_time=None,
        shutdown_requested=lambda: False,
    )

    try:
        asyncio.run(_serve(args))
    except RuntimeError as exc:
        assert 'Linux system trust-store install failed' in str(exc)
    else:
        msg = 'expected required system CA failure'
        raise AssertionError(msg)

    assert hosts_calls == []


def test_repair_sober_cert_ownership_repairs_only_user_home_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / 'home'
    cert = (
        home
        / '.var'
        / 'app'
        / 'org.vinegarhq.Sober'
        / 'data'
        / 'sober'
        / 'asset_overlay'
        / 'ssl'
        / 'cacert.pem'
    )
    cert.parent.mkdir(parents=True)
    cert.write_text('cert', encoding='utf-8')
    chowned: list[tuple[Path, int, int]] = []
    real_stat = daemon.os.stat
    real_fstat = daemon.os.fstat

    class Pw:
        pw_dir = str(home)
        pw_gid = 1000

    def as_root_owned(info: os.stat_result) -> os.stat_result:
        fields = list(info)
        fields[4] = fields[5] = 0
        return os.stat_result(fields)

    def fake_stat(path: str, *, dir_fd: int, follow_symlinks: bool) -> os.stat_result:
        return as_root_owned(real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks))

    def fake_fstat(fd: int) -> os.stat_result:
        return as_root_owned(real_fstat(fd))

    def getpwuid(_uid: int) -> Pw:
        return Pw()

    def fchown(fd: int, uid: int, gid: int) -> None:
        chowned.append((Path(f'/dev/fd/{fd}').resolve(), uid, gid))

    monkeypatch.setattr(daemon.pwd, 'getpwuid', getpwuid)
    monkeypatch.setattr(daemon.os, 'fchown', fchown)
    with monkeypatch.context() as patched:
        # Path.resolve() relies on the real calls, so patch them only in the helper
        patched.setattr(
            daemon,
            'os',
            SimpleNamespace(**{**vars(os), 'stat': fake_stat, 'fstat': fake_fstat}),
        )
        _repair_sober_cert_ownership(1000, 1000)

    assert chowned == [
        (cert.parent.parent, 1000, 1000),
        (cert.parent, 1000, 1000),
        (cert, 1000, 1000),
    ]


def test_privileged_relay_shutdown_closes_persistent_client_without_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live keep-alive connection must not pin helper teardown for eight seconds."""

    # No root privileges or actual /etc/hosts edits in this test.
    def fake_validate(_args: object) -> tuple[int, int]:
        return os.getuid(), os.getgid()

    def no_system_ca(*_args: object, **_kwargs: object) -> None:
        return None

    def fake_hosts(_hosts: set[str]) -> bool:
        return False

    def parent_alive(_pid: int, _start_time: str | None) -> bool:
        return True

    monkeypatch.setattr(daemon, '_validate_runtime_args', fake_validate)
    monkeypatch.setattr(daemon, '_repair_config_ownership', _noop)
    monkeypatch.setattr(daemon, '_repair_sober_cert_ownership', _noop)
    monkeypatch.setattr(daemon, '_ensure_system_ca_for_hosts', no_system_ca)
    monkeypatch.setattr(daemon, '_apply_hosts_or_use_existing_read_only', fake_hosts)
    monkeypatch.setattr(daemon, '_clear_hosts', _noop)
    monkeypatch.setattr(daemon, '_flush_dns', _noop)
    monkeypatch.setattr(daemon, '_remove_boot_guard', _noop)
    monkeypatch.setattr(daemon, '_parent_alive', parent_alive)
    monkeypatch.setattr(daemon, '_log', _noop)

    async def run() -> None:
        config_dir = tmp_path / 'Fleasion'
        config_dir.mkdir()
        stop_file = config_dir / daemon.HELPER_STOP_NAME
        ready_file = config_dir / daemon.HELPER_READY_NAME
        backend_connected = asyncio.Event()
        relay_started = asyncio.Event()
        relay_ports: list[int] = []
        backend_tasks: set[asyncio.Task[None]] = set()

        async def backend(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.current_task()
            if task is not None:
                backend_tasks.add(task)
            try:
                backend_connected.set()
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                if task is not None:
                    backend_tasks.discard(task)

        backend_server = await asyncio.start_server(backend, '127.0.0.1', 0)
        backend_port = backend_server.sockets[0].getsockname()[1]
        start_server_original = asyncio.start_server

        async def track_server(
            callback: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
            host: str,
            port: int,
        ) -> asyncio.AbstractServer:
            server = await start_server_original(callback, host, port)
            relay_ports.append(server.sockets[0].getsockname()[1])
            relay_started.set()
            return server

        monkeypatch.setattr(daemon.asyncio, 'start_server', track_server)
        args = SimpleNamespace(
            hosts='gamejoin.roblox.com',
            stop_file=str(stop_file),
            ready_file=str(ready_file),
            hosts_file=None,
            config_dir=str(config_dir),
            owner_uid=os.getuid(),
            owner_gid=os.getgid(),
            ca_cert=None,
            require_system_ca=False,
            backend_host='127.0.0.1',
            backend_port=backend_port,
            listen_host='127.0.0.1',
            listen_port=0,
            parent_pid=os.getpid(),
            parent_start_time=None,
            shutdown_requested=lambda: False,
        )
        daemon_task = asyncio.create_task(_serve(args))
        client_writer: asyncio.StreamWriter | None = None
        try:
            await asyncio.wait_for(relay_started.wait(), timeout=2)
            _client_reader, client_writer = await asyncio.open_connection(
                '127.0.0.1', relay_ports[0]
            )
            await asyncio.wait_for(backend_connected.wait(), timeout=2)
            # Keep the client TCP session open while requesting helper shutdown.
            stop_file.touch()
            assert await asyncio.wait_for(asyncio.shield(daemon_task), timeout=2) == 0
            assert not ready_file.exists()
            assert not stop_file.exists()
        finally:
            if client_writer is not None:
                client_writer.close()
                await client_writer.wait_closed()
            if not daemon_task.done():
                daemon_task.cancel()
            await asyncio.gather(daemon_task, return_exceptions=True)
            backend_server.close()
            for task in tuple(backend_tasks):
                task.cancel()
            await asyncio.gather(*backend_tasks, return_exceptions=True)
            await backend_server.wait_closed()

    asyncio.run(run())


def test_live_delta_keeps_alias_on_same_managed_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / 'hosts'
    monkeypatch.setattr(daemon, 'HOSTS_FILE', path)
    path.write_text(
        '127.0.0.1 gamejoin.roblox.com clientsettings.roblox.com # Fleasion proxy entry\n',
        encoding='utf-8',
    )
    _apply_hosts_delta(
        {'gamejoin.roblox.com', 'clientsettings.roblox.com'}, {'gamejoin.roblox.com'}
    )
    assert path.read_text(encoding='utf-8') == (
        '127.0.0.1 gamejoin.roblox.com # Fleasion proxy entry\n'
    )
