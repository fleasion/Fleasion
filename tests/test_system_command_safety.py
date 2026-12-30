"""Trust store, process, DNS, firewall and certificate checks around system commands."""

import base64
import codecs
import datetime as dt
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from fleasion.app import elevation
from fleasion.proxy.system import dns, host_os, processes, trust_store
from fleasion.utils.linux import proxy_helper as linux_proxy_helper
from fleasion.utils.security import certs
from fleasion.utils.windows import firewall


def _self_signed_ca(
    common_name: str, organization: str
) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
        ]
    )
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return cert, key


def _thumbprint(cert: x509.Certificate) -> str:
    return cert.fingerprint(hashes.SHA1()).hex().upper()  # ruff: ignore[insecure-hash-function]


#
# Windows root store
#


def test_root_cleanup_only_removes_old_fleasion_certificates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unrelated, _key = _self_signed_ca('Contoso Root', 'Contoso')
    old, _key = _self_signed_ca('Fleasion Proxy CA', 'Fleasion')
    current, _key = _self_signed_ca('Fleasion Proxy CA', 'Fleasion')
    installed = [unrelated, old, current]

    # Python lists the user's own store as well, which certutil doesn't search
    personal, _key = _self_signed_ca('Fleasion Proxy CA', 'Fleasion')

    # certutil prints the hash of a certificate below its names
    listing = 'Root "Trusted Root Certification Authorities"\n' + ''.join(
        f'================ Certificate {index} ================\n'
        f'Serial Number: {cert.serial_number:x}\n'
        f'Issuer: {cert.issuer.rfc4514_string()}\n'
        f'Subject: {cert.subject.rfc4514_string()}\n'
        'Signature matches Public Key\n'
        f'Cert Hash(sha1): {_thumbprint(cert).lower()}\n'
        for index, cert in enumerate(installed)
    )
    deleted: list[str] = []

    def run(args: list[str], **_kwargs: object) -> SimpleNamespace:
        if args[1] == '-delstore':
            deleted.append(args[3].upper())
        return SimpleNamespace(returncode=0, stdout=listing.encode(), stderr=b'')

    def enum_certificates(store: str) -> list[tuple[bytes, str, bool]]:
        assert store.upper() == 'ROOT'
        return [
            (cert.public_bytes(serialization.Encoding.DER), 'x509_asn', True)
            for cert in (*installed, personal)
        ]

    monkeypatch.setattr(host_os, 'run_binary_command', run)
    monkeypatch.setattr(host_os.windows_subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr('ssl.enum_certificates', enum_certificates, raising=False)

    trust_store.install_ca_into_windows_root(
        tmp_path / 'ca.crt', current.public_bytes(serialization.Encoding.PEM).decode()
    )

    assert deleted == [_thumbprint(old)]


#
# Fleasion's own CA
#


def _store_ca(ca_dir: Path, common_name: str, organization: str) -> bytes:
    cert, key = _self_signed_ca(common_name, organization)
    ca_dir.mkdir()
    pem = cert.public_bytes(serialization.Encoding.PEM)
    (ca_dir / 'ca.crt').write_bytes(pem)
    (ca_dir / 'ca.key').write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return pem


def test_ca_with_another_name_is_not_reused(tmp_path: Path) -> None:
    pem = _store_ca(tmp_path / 'proxy_ca', 'Contoso Root', 'Contoso')

    ca_cert, _ca_key = certs.generate_ca(tmp_path / 'proxy_ca')

    assert ca_cert.read_bytes() != pem
    generated = x509.load_pem_x509_certificate(ca_cert.read_bytes())
    assert generated.subject.rfc4514_string() == 'O=Fleasion,CN=Fleasion Proxy CA'


def test_generated_ca_is_reused(tmp_path: Path) -> None:
    ca_cert, _ca_key = certs.generate_ca(tmp_path / 'proxy_ca')
    pem = ca_cert.read_bytes()

    assert certs.generate_ca(tmp_path / 'proxy_ca')[0].read_bytes() == pem


#
# Proxy owner
#


def test_live_owner_blocks_cleanup_but_a_reused_pid_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == 'win32':
        pytest.skip('runs a POSIX command')
    pid_file = tmp_path / 'owner.pid'
    monkeypatch.setattr(processes, 'PROXY_OWNER_PID_FILE', pid_file)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', False)

    with subprocess.Popen(['sleep', '30']) as other:
        try:
            pid_file.write_text(str(other.pid), encoding='utf-8')
            assert processes.other_proxy_owner_alive()

            # The file was written long before the process that now has the PID started
            hour_ago = time.time() - 3600
            os.utime(pid_file, (hour_ago, hour_ago))
            assert not processes.other_proxy_owner_alive()
        finally:
            other.kill()


def test_windows_process_start_is_compared_with_the_owner_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / 'owner.pid'
    pid_file.write_text('4242', encoding='utf-8')
    written = pid_file.stat().st_mtime
    started = written - 60

    class Kernel32:
        def OpenProcess(self, _access: int, _inherit: bool, _pid: int) -> int:
            return 7

        def GetExitCodeProcess(self, _handle: int, code: object) -> int:
            cast('SimpleNamespace', code)._obj.value = 259
            return 1

        def GetProcessTimes(self, _handle: int, created: object, *_others: object) -> int:
            # The microprofiler declares this type for the whole app
            filetime = cast('SimpleNamespace', created)._obj
            assert isinstance(filetime, wintypes.FILETIME)

            # FILETIME counts 100 ns steps since 1601
            ticks = int((started + 11644473600) * 10**7)
            filetime.dwLowDateTime = ticks & 0xFFFFFFFF
            filetime.dwHighDateTime = ticks >> 32
            return 1

        def CloseHandle(self, _handle: int) -> int:
            return 1

    monkeypatch.setattr(processes, 'PROXY_OWNER_PID_FILE', pid_file)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(
        host_os, 'windows_ctypes', SimpleNamespace(windll=SimpleNamespace(kernel32=Kernel32()))
    )

    assert processes.other_proxy_owner_alive()
    started = written + 3600
    assert not processes.other_proxy_owner_alive()


#
# DNS
#


@pytest.mark.parametrize(
    ('ip', 'routable'),
    [
        ('100.64.0.1', False),
        ('100.96.12.3', False),
        ('100.127.255.254', False),
        ('100.63.255.254', True),
        ('100.128.0.1', True),
        ('128.116.1.1', True),
        ('2606:4700::1111', True),
    ],
)
def test_carrier_grade_nat_addresses_are_not_public(ip: str, routable: bool) -> None:
    check = cast('Callable[[str], bool]', vars(dns)['_is_routable_public_ip'])
    assert check(ip) is routable


#
# Command output on a localised Windows
#


@pytest.fixture
def german_code_page() -> Iterator[None]:
    """Give Linux the codec that Python on Windows calls 'oem'."""

    def find(name: str) -> codecs.CodecInfo | None:
        return codecs.lookup('cp850') if name == 'oem' else None

    if sys.platform != 'win32':
        codecs.register(find)
    yield
    if sys.platform != 'win32':
        codecs.unregister(find)


def _print_german(tmp_path: Path, text: str) -> str:
    encoded = base64.b64encode(text.encode('cp850')).decode()
    script = tmp_path / 'tool'
    script.write_text(
        f'#!{sys.executable}\n'
        f'import base64, sys\nsys.stdout.buffer.write(base64.b64decode("{encoded}"))\n',
        encoding='utf-8',
    )
    script.chmod(0o755)
    return str(script)


@pytest.mark.skipif(sys.platform == 'win32', reason='runs a script through its first line')
@pytest.mark.usefixtures('german_code_page')
def test_firewall_status_reads_localised_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / 'Müller' / 'Fleasion.exe'
    tool = _print_german(
        tmp_path,
        'Regelname: Fleasion - Allow inbound (Private,Public)\n'
        'Regelname: Fleasion - Allow outbound (Private,Public)\n'
        f'Profile: Privat,Öffentlich\nProgramm: {executable}\n',
    )
    monkeypatch.setattr(firewall.sys, 'platform', 'win32')
    monkeypatch.setattr(firewall, '_netsh_executable', lambda: tool)

    status = firewall.get_fleasion_firewall_rule_status(executable)

    assert status['missing'] == []
    assert status['ok'] is True


@pytest.mark.skipif(sys.platform == 'win32', reason='runs a script through its first line')
@pytest.mark.usefixtures('german_code_page')
def test_system_commands_read_localised_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_os, 'COMMAND_ENCODING', 'oem', raising=False)

    result = host_os.run_text_command([_print_german(tmp_path, 'ABHÖREN')], timeout=10)

    assert result.stdout == 'ABHÖREN'


#
# Firewall rules
#


_RULE_NAMES = (
    'Fleasion - Allow inbound (Private,Public)',
    'Fleasion - Allow outbound (Private,Public)',
)


class _Netsh:
    """The part of ``netsh advfirewall`` that decides how many rules exist."""

    def __init__(self) -> None:
        self.rules: list[tuple[str, str]] = []
        self.fail_add = False

    def run(self, command: list[str], **_kwargs: object) -> SimpleNamespace:
        action = command[3]
        options = dict(option.split('=', 1) for option in command[5:] if '=' in option)
        name = options['name']
        if action == 'add':
            if self.fail_add:
                return SimpleNamespace(returncode=1, stdout='', stderr='Access is denied.')
            self.rules.append((name, options['program']))
            return SimpleNamespace(returncode=0, stdout='Ok.', stderr='')
        kept = [rule for rule in self.rules if rule[0] != name]
        changed = [(name, options.get('program', ''))] * (len(self.rules) - len(kept))
        found = bool(changed)
        self.rules = [*kept, *changed] if action == 'set' else kept
        return SimpleNamespace(returncode=0 if found else 1, stdout='', stderr='')


def test_repeated_firewall_setup_leaves_one_rule_each(monkeypatch: pytest.MonkeyPatch) -> None:
    netsh = _Netsh()
    monkeypatch.setattr(firewall.sys, 'platform', 'win32')
    monkeypatch.setattr(firewall, '_is_admin', lambda: True)
    monkeypatch.setattr(firewall.subprocess, 'run', netsh.run)

    assert firewall.install_fleasion_firewall_rules('/old/Fleasion.exe')['ok']
    result = firewall.install_fleasion_firewall_rules('/new/Fleasion.exe')

    assert result['ok']
    assert sorted(netsh.rules) == [
        (name, str(Path('/new/Fleasion.exe').resolve()))
        for name in _RULE_NAMES
    ]


@pytest.mark.parametrize('present', [_RULE_NAMES, _RULE_NAMES[:1], ()])
def test_firewall_setup_that_cannot_add_rules_keeps_the_ones_there(
    present: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    program = str(Path('/apps/Fleasion.exe').resolve())
    netsh = _Netsh()
    netsh.rules = [(name, program) for name in present]
    netsh.fail_add = True
    monkeypatch.setattr(firewall.sys, 'platform', 'win32')
    monkeypatch.setattr(firewall, '_is_admin', lambda: True)
    monkeypatch.setattr(firewall.subprocess, 'run', netsh.run)

    result = firewall.install_fleasion_firewall_rules(program)

    assert result['ok'] is (present == _RULE_NAMES)
    assert result['rules'] == [*present]
    assert sorted(netsh.rules) == [(name, program) for name in present]


#
# macOS administrator log
#


@pytest.mark.parametrize('frozen', [False, True])
def test_macos_administrator_log_is_kept_with_the_system_logs(
    monkeypatch: pytest.MonkeyPatch, frozen: bool
) -> None:
    scripts: list[str] = []

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        scripts.append(command[-1])
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def resolve(name: str) -> str:
        return name

    monkeypatch.setattr(elevation, '_run_trusted_text_command', run)
    monkeypatch.setattr(elevation, '_resolve_executable', resolve)
    monkeypatch.setattr(elevation.sys, 'frozen', frozen, raising=False)

    assert elevation.relaunch_as_admin_macos(extra_args='', wait_for_completion=False)

    assert '>/tmp/' not in scripts[0]
    assert '>/var/log/fleasion-admin.log 2>&1' in scripts[0]


def test_macos_administrator_prompt_keeps_a_home_folder_with_accents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts: list[str] = []

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        scripts.append(command[-1])
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def resolve(name: str) -> str:
        return name

    monkeypatch.setattr(elevation, '_run_trusted_text_command', run)
    monkeypatch.setattr(elevation, '_resolve_executable', resolve)
    monkeypatch.setattr(elevation.Path, 'home', lambda: Path('/Users/Łukasz'))

    assert elevation.relaunch_as_admin_macos(extra_args='', wait_for_completion=False)

    # AppleScript has no escape for these letters
    assert '/Users/Łukasz' in scripts[0]


#
# Linux browser certificates
#


def test_stuck_certutil_only_fails_its_own_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca_cert = tmp_path / 'ca.crt'
    ca_cert.write_text('ca', encoding='utf-8')
    commands: list[str] = []

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        commands.append(command[1])
        if command[1] == '-D':
            raise subprocess.TimeoutExpired(command, 10)
        return SimpleNamespace(returncode=255, stdout='', stderr='not found')

    monkeypatch.setattr(linux_proxy_helper.subprocess, 'run', run)
    install = cast(
        'Callable[[str, Path, Path], dict[str, object]]',
        vars(linux_proxy_helper)['_install_ca_into_nss_db'],
    )

    result = install('/usr/bin/certutil', tmp_path / 'nssdb', ca_cert)

    assert result['ok'] is False
    assert 'timed out' in str(result['error'])
    assert commands == ['-L', '-D']
