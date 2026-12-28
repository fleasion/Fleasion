from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Never, TypedDict, cast

import pytest

from fleasion.utils.linux import proxy_helper as linux_proxy_helper

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='Linux-only proxy helper tests')


class _InstallState(TypedDict, total=False):
    ok: bool
    kwargs: dict[str, object]


class _CompletedInstallState(TypedDict):
    ok: bool
    kwargs: dict[str, object]


class _Process:
    @staticmethod
    def poll() -> None:
        return None


def _pkexec_only(name: str) -> str | None:
    return '/usr/bin/pkexec' if name == 'pkexec' else None


def _pkexec_or_usr_sbin(name: str) -> str:
    return '/usr/bin/pkexec' if name == 'pkexec' else f'/usr/sbin/{name}'


def _pkexec_always(_name: str) -> str:
    return '/usr/bin/pkexec'


def _update_ca_certificates_only(name: str) -> str | None:
    return f'/usr/sbin/{name}' if name == 'update-ca-certificates' else None


def _which_none(_name: str) -> None:
    return None


def _helper_install_succeeds(**_kwargs: object) -> bool:
    return True


def _ca_current(_path: Path) -> bool:
    return True


def _ca_stale(_path: Path) -> bool:
    return False


def _system_ca_install_current(_path: Path) -> linux_proxy_helper.JsonObject:
    return {'ok': True, 'stores': ['system-ca:already-current']}


def _system_ca_install_unsupported(_path: Path) -> linux_proxy_helper.JsonObject:
    return {'ok': False, 'error': 'no_supported_system_trust_store'}


def _unexpected_system_ca_install(_path: Path) -> Never:
    message = 'separate system CA prompt should not run'
    raise AssertionError(message)


def _ready_system_ca_ok() -> linux_proxy_helper.JsonObject:
    return {'ok': True, 'system_ca': {'ok': True}}


def _ready_ok() -> linux_proxy_helper.JsonObject:
    return {'ok': True}


def _readonly_install_failure(**_kwargs: object) -> linux_proxy_helper.JsonObject:
    return {
        'ok': False,
        'error': (
            "[Errno 30] Read-only file system: '/usr/local/libexec/fleasion-linux-proxy-helper'"
        ),
    }


def _existing_nss_dbs(home: Path) -> list[Path]:
    implementation = cast(
        'Callable[[Path], list[Path]]',
        vars(linux_proxy_helper)['_existing_nss_dbs'],
    )
    return implementation(home)


def _install_ca_into_nss_db(
    certutil: str, db_dir: Path, ca_cert_path: Path
) -> linux_proxy_helper.JsonObject:
    implementation = cast(
        'Callable[[str, Path, Path], linux_proxy_helper.JsonObject]',
        vars(linux_proxy_helper)['_install_ca_into_nss_db'],
    )
    return implementation(certutil, db_dir, ca_cert_path)


def test_start_helper_requires_ca_cert_when_system_trust_is_required(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[object, ...]] = []

    def fake_popen(*args: object, **_kwargs: object) -> None:
        calls.append(args)

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_popen_host_command', fake_popen)

    assert (
        linux_proxy_helper.start_helper({'apis.roblox.com'}, require_system_ca=True, timeout=0.01)
        is False
    )
    assert calls == []


def test_start_helper_passes_required_system_ca_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    popen_kwargs: list[dict[str, object]] = []
    ca = tmp_path / 'ca.crt'
    ca.write_text('ca', encoding='utf-8')

    def fake_popen(cmd: list[str], **kwargs: object) -> _Process:
        commands.append(cmd)
        popen_kwargs.append(kwargs)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_helper_command', lambda: ['/opt/fleasion-helper'])
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper, 'ensure_privileged_helper_installed', _helper_install_succeeds
    )
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_store_supported', lambda: True)
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_is_current', _ca_current)
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_needs_install', _ca_stale)
    monkeypatch.setattr(
        linux_proxy_helper,
        '_install_ca_into_linux_system_store',
        _system_ca_install_current,
    )
    monkeypatch.setattr(linux_proxy_helper, '_popen_host_command', fake_popen)
    monkeypatch.setattr(
        linux_proxy_helper,
        '_read_ready',
        _ready_system_ca_ok,
    )

    assert (
        linux_proxy_helper.start_helper(
            {'apis.roblox.com'},
            ca_cert_path=ca,
            require_system_ca=True,
            timeout=1.0,
        )
        is True
    )

    assert '--ca-cert' in commands[0]
    assert str(ca) in commands[0]
    assert '--hosts-file' in commands[0]
    assert str(tmp_path / 'hosts.json') in commands[0]
    assert '--parent-start-time' in commands[0]
    assert '12345' in commands[0]
    assert '--require-system-ca' in commands[0]
    assert len(popen_kwargs) == 1
    assert set(popen_kwargs[0]) == {'stdout', 'stderr'}
    assert 'start_new_session' not in popen_kwargs[0]


def test_start_helper_does_not_reinstall_system_ca_when_current(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    install_calls: list[Path] = []
    ca = tmp_path / 'ca.crt'
    ca.write_text('ca', encoding='utf-8')

    def fake_system_ca_install(path: Path) -> linux_proxy_helper.JsonObject:
        install_calls.append(path)
        return {'ok': True}

    def fake_popen(cmd: list[str], **_kwargs: object) -> _Process:
        commands.append(cmd)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_helper_command', lambda: ['/opt/fleasion-helper'])
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper, 'ensure_privileged_helper_installed', _helper_install_succeeds
    )
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_store_supported', lambda: True)
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_is_current', _ca_current)
    monkeypatch.setattr(
        linux_proxy_helper,
        '_install_ca_into_linux_system_store',
        fake_system_ca_install,
    )
    monkeypatch.setattr(
        linux_proxy_helper,
        '_popen_host_command',
        fake_popen,
    )
    monkeypatch.setattr(linux_proxy_helper, '_read_ready', _ready_system_ca_ok)

    assert (
        linux_proxy_helper.start_helper(
            {'apis.roblox.com'},
            ca_cert_path=ca,
            require_system_ca=True,
            timeout=1.0,
        )
        is True
    )

    assert install_calls == []
    assert commands


def test_start_helper_combines_helper_update_with_missing_system_ca(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    installed: _InstallState = {'ok': False}
    ca = tmp_path / 'ca.crt'
    ca.write_text('ca', encoding='utf-8')

    def fake_install(**kwargs: object) -> linux_proxy_helper.JsonObject:
        installed['ok'] = True
        installed['kwargs'] = kwargs
        return {
            'ok': True,
            'helper': str(linux_proxy_helper.INSTALLED_HELPER_PATH),
            'promptless_rule': None,
            'system_ca': {'ok': True, 'stores': ['update-ca-certificates']},
        }

    def fake_popen(cmd: list[str], **_kwargs: object) -> _Process:
        commands.append(cmd)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_is_trusted_installed_helper', lambda: installed['ok'])
    monkeypatch.setattr(linux_proxy_helper, '_installed_policy_is_current', lambda: installed['ok'])
    monkeypatch.setattr(
        linux_proxy_helper, '_installed_helper_metadata_is_current', lambda: installed['ok']
    )
    monkeypatch.setattr(
        linux_proxy_helper, '_persistent_helper_install_path_is_read_only', lambda: False
    )
    monkeypatch.setattr(linux_proxy_helper, 'install_privileged_helper', fake_install)
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_store_supported', lambda: True)
    monkeypatch.setattr(
        linux_proxy_helper,
        '_install_ca_into_linux_system_store',
        _unexpected_system_ca_install,
    )
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper,
        '_popen_host_command',
        fake_popen,
    )
    monkeypatch.setattr(linux_proxy_helper, '_read_ready', _ready_system_ca_ok)

    def current_after_helper(_path: Path) -> bool:
        return installed['ok']

    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_is_current', current_after_helper)

    assert (
        linux_proxy_helper.start_helper(
            {'apis.roblox.com'},
            ca_cert_path=ca,
            require_system_ca=True,
            timeout=1.0,
        )
        is True
    )

    assert cast('_CompletedInstallState', installed)['kwargs'] == {
        'enable_promptless': True,
        'ca_cert_path': ca,
    }
    assert commands[0][1] == str(linux_proxy_helper.INSTALLED_HELPER_PATH)


def test_start_helper_does_not_require_system_ca_when_store_is_unsupported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    ca = tmp_path / 'ca.crt'
    ca.write_text('ca', encoding='utf-8')

    def fake_popen(cmd: list[str], **_kwargs: object) -> _Process:
        commands.append(cmd)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_helper_command', lambda: ['/opt/fleasion-helper'])
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper, 'ensure_privileged_helper_installed', _helper_install_succeeds
    )
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_store_supported', lambda: False)
    monkeypatch.setattr(
        linux_proxy_helper,
        '_popen_host_command',
        fake_popen,
    )
    monkeypatch.setattr(
        linux_proxy_helper,
        '_read_ready',
        lambda: {
            'ok': True,
            'system_ca': {'ok': False, 'error': 'no_supported_system_trust_store'},
        },
    )

    assert (
        linux_proxy_helper.start_helper(
            {'apis.roblox.com'},
            ca_cert_path=ca,
            require_system_ca=True,
            timeout=1.0,
        )
        is True
    )

    assert '--ca-cert' in commands[0]
    assert str(ca) in commands[0]
    assert '--require-system-ca' not in commands[0]


def test_start_helper_continues_when_privileged_system_ca_install_is_unsupported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    ca = tmp_path / 'ca.crt'
    ca.write_text('ca', encoding='utf-8')

    def fake_popen(cmd: list[str], **_kwargs: object) -> _Process:
        commands.append(cmd)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_or_usr_sbin,
    )
    monkeypatch.setattr(linux_proxy_helper, '_helper_command', lambda: ['/opt/fleasion-helper'])
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper, 'ensure_privileged_helper_installed', _helper_install_succeeds
    )
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_store_supported', lambda: True)
    monkeypatch.setattr(linux_proxy_helper, 'linux_system_ca_is_current', _ca_stale)
    monkeypatch.setattr(
        linux_proxy_helper,
        '_install_ca_into_linux_system_store',
        _system_ca_install_unsupported,
    )
    monkeypatch.setattr(
        linux_proxy_helper,
        '_popen_host_command',
        fake_popen,
    )
    monkeypatch.setattr(
        linux_proxy_helper,
        '_read_ready',
        lambda: {
            'ok': True,
            'system_ca': {'ok': False, 'error': 'no_supported_system_trust_store'},
        },
    )

    assert (
        linux_proxy_helper.start_helper(
            {'apis.roblox.com'},
            ca_cert_path=ca,
            require_system_ca=True,
            timeout=1.0,
        )
        is True
    )

    assert '--ca-cert' in commands[0]
    assert str(ca) in commands[0]
    assert '--require-system-ca' not in commands[0]


def test_start_helper_installs_persistent_helper_before_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    installed: _InstallState = {'ok': False}

    def fake_install(**kwargs: object) -> linux_proxy_helper.JsonObject:
        installed['ok'] = True
        installed['kwargs'] = kwargs
        return {
            'ok': True,
            'helper': str(linux_proxy_helper.INSTALLED_HELPER_PATH),
            'promptless_rule': None,
        }

    def fake_popen(cmd: list[str], **_kwargs: object) -> _Process:
        commands.append(cmd)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_is_trusted_installed_helper', lambda: installed['ok'])
    monkeypatch.setattr(linux_proxy_helper, '_installed_policy_is_current', lambda: installed['ok'])
    monkeypatch.setattr(
        linux_proxy_helper, '_installed_helper_metadata_is_current', lambda: installed['ok']
    )
    monkeypatch.setattr(
        linux_proxy_helper, '_persistent_helper_install_path_is_read_only', lambda: False
    )
    monkeypatch.setattr(linux_proxy_helper, 'install_privileged_helper', fake_install)
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper,
        '_popen_host_command',
        fake_popen,
    )
    monkeypatch.setattr(linux_proxy_helper, '_read_ready', _ready_ok)

    assert linux_proxy_helper.start_helper({'gamejoin.roblox.com'}, timeout=1.0) is True

    assert cast('_CompletedInstallState', installed)['kwargs'] == {'enable_promptless': True}
    assert commands[0][1] == str(linux_proxy_helper.INSTALLED_HELPER_PATH)


def test_start_helper_uses_source_helper_when_persistent_install_path_is_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []

    def fake_popen(cmd: list[str], **_kwargs: object) -> _Process:
        commands.append(cmd)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, '_force_source_helper_for_session', False)
    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_is_trusted_installed_helper', lambda: False)
    monkeypatch.setattr(linux_proxy_helper, '_installed_policy_is_current', lambda: False)
    monkeypatch.setattr(linux_proxy_helper, '_installed_helper_metadata_is_current', lambda: False)
    monkeypatch.setattr(
        linux_proxy_helper, '_persistent_helper_install_path_is_read_only', lambda: False
    )
    monkeypatch.setattr(
        linux_proxy_helper,
        'install_privileged_helper',
        _readonly_install_failure,
    )
    monkeypatch.setattr(
        linux_proxy_helper, '_source_helper_command', lambda: ['/current/fleasion-helper']
    )
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper,
        '_popen_host_command',
        fake_popen,
    )
    monkeypatch.setattr(linux_proxy_helper, '_read_ready', _ready_ok)

    assert linux_proxy_helper.start_helper({'gamejoin.roblox.com'}, timeout=1.0) is True

    assert commands[0][:2] == ['/usr/bin/pkexec', '/current/fleasion-helper']


def test_start_helper_skips_persistent_install_prompt_when_install_path_mount_is_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    install_calls: list[dict[str, object]] = []

    def fake_install(**kwargs: object) -> linux_proxy_helper.JsonObject:
        install_calls.append(kwargs)
        return {'ok': True}

    def fake_popen(cmd: list[str], **_kwargs: object) -> _Process:
        commands.append(cmd)
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, '_force_source_helper_for_session', False)
    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(linux_proxy_helper, '_is_trusted_installed_helper', lambda: False)
    monkeypatch.setattr(linux_proxy_helper, '_installed_policy_is_current', lambda: False)
    monkeypatch.setattr(linux_proxy_helper, '_installed_helper_metadata_is_current', lambda: False)
    monkeypatch.setattr(
        linux_proxy_helper, '_persistent_helper_install_path_is_read_only', lambda: True
    )
    monkeypatch.setattr(
        linux_proxy_helper,
        'install_privileged_helper',
        fake_install,
    )
    monkeypatch.setattr(
        linux_proxy_helper, '_source_helper_command', lambda: ['/current/fleasion-helper']
    )
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(
        linux_proxy_helper,
        '_popen_host_command',
        fake_popen,
    )
    monkeypatch.setattr(linux_proxy_helper, '_read_ready', _ready_ok)

    assert linux_proxy_helper.start_helper({'gamejoin.roblox.com'}, timeout=1.0) is True

    assert install_calls == []
    assert commands[0][:2] == ['/usr/bin/pkexec', '/current/fleasion-helper']


def test_start_helper_records_read_only_hosts_ready_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ready: linux_proxy_helper.JsonObject = {
        'ok': False,
        'code': 'linux_hosts_read_only',
        'error': "[Errno 30] Read-only file system: '/etc/hosts'",
        'hosts': ['assetdelivery.roblox.com', 'gamejoin.roblox.com'],
    }

    def fake_popen(*_args: object, **_kwargs: object) -> _Process:
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _pkexec_only,
    )
    monkeypatch.setattr(
        linux_proxy_helper, 'ensure_privileged_helper_installed', _helper_install_succeeds
    )
    monkeypatch.setattr(linux_proxy_helper, '_current_process_start_time', lambda: '12345')
    monkeypatch.setattr(linux_proxy_helper, '_popen_host_command', fake_popen)
    monkeypatch.setattr(linux_proxy_helper, '_read_ready', lambda: ready)

    assert linux_proxy_helper.start_helper({'gamejoin.roblox.com'}, timeout=1.0) is False
    assert linux_proxy_helper.last_start_error_details() == ready


@pytest.mark.parametrize('answered', [True, False])
def test_only_an_unanswered_password_prompt_leaves_a_stop_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answered: bool
) -> None:
    """A helper that failed may share the stop file with one that is still running."""
    ready: linux_proxy_helper.JsonObject = {'ok': False, 'error': 'Address already in use'}

    def fake_popen(*_args: object, **_kwargs: object) -> _Process:
        return _Process()

    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_READY_FILE', tmp_path / 'ready.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_STOP_FILE', tmp_path / 'stop')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', tmp_path / 'hosts.json')
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_LOG_FILE', tmp_path / 'helper.log')
    monkeypatch.setattr(linux_proxy_helper.shutil, 'which', _pkexec_only)
    monkeypatch.setattr(
        linux_proxy_helper, 'ensure_privileged_helper_installed', _helper_install_succeeds
    )
    monkeypatch.setattr(linux_proxy_helper, '_popen_host_command', fake_popen)
    monkeypatch.setattr(linux_proxy_helper, '_read_ready', lambda: ready if answered else None)

    assert not linux_proxy_helper.start_helper({'gamejoin.roblox.com'}, timeout=0.01)

    assert (tmp_path / 'stop').exists() is not answered


def test_update_helper_hosts_writes_atomic_hosts_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hosts_file = tmp_path / 'hosts.json'
    monkeypatch.setattr(linux_proxy_helper, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(linux_proxy_helper, 'HELPER_HOSTS_FILE', hosts_file)

    assert (
        linux_proxy_helper.update_helper_hosts({'gamejoin.roblox.com', 'apis.roblox.com'}) is True
    )

    assert (
        hosts_file.read_text(encoding='utf-8')
        == '{"hosts":["apis.roblox.com","gamejoin.roblox.com"]}'
    )


def test_cleanup_hosts_with_pkexec_runs_one_shot_root_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    monkeypatch.setattr(linux_proxy_helper.shutil, 'which', _pkexec_always)
    monkeypatch.setattr(linux_proxy_helper, '_helper_command', lambda: ['/opt/fleasion-helper'])

    class Result:
        returncode = 0
        stdout = ''
        stderr = ''

    def fake_run(command: list[str], **_kwargs: object) -> Result:
        commands.append(command)
        return Result()

    monkeypatch.setattr(
        linux_proxy_helper,
        '_run_host_command',
        fake_run,
    )

    assert linux_proxy_helper.cleanup_hosts_with_pkexec()
    assert commands == [['/usr/bin/pkexec', '/opt/fleasion-helper', '--cleanup-hosts']]


def test_existing_nss_dbs_finds_shared_and_firefox_profiles(tmp_path: Path) -> None:
    home = tmp_path / 'home'
    shared = home / '.pki' / 'nssdb'
    shared.mkdir(parents=True)
    firefox = home / '.mozilla' / 'firefox' / 'abc.default-release'
    firefox.mkdir(parents=True)
    (firefox / 'cert9.db').write_bytes(b'')
    empty_profile = home / '.mozilla' / 'firefox' / 'empty.default'
    empty_profile.mkdir(parents=True)

    assert set(_existing_nss_dbs(home)) == {shared, firefox}


def test_install_ca_into_nss_db_replaces_then_adds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    class Result:
        returncode = 0
        stdout = ''
        stderr = ''

    def fake_run(args: list[str], **kwargs: object) -> Result:
        calls.append((args, kwargs))

        return Result()

    monkeypatch.setattr(linux_proxy_helper.subprocess, 'run', fake_run)

    result = _install_ca_into_nss_db(
        '/usr/bin/certutil',
        tmp_path / 'nssdb',
        tmp_path / 'ca.crt',
    )

    assert result == {'db': str(tmp_path / 'nssdb'), 'ok': True, 'status': 'installed'}
    assert calls[0][0][:5] == [
        '/usr/bin/certutil',
        '-D',
        '-d',
        f'sql:{tmp_path / "nssdb"}',
        '-n',
    ]
    assert calls[1][0] == [
        '/usr/bin/certutil',
        '-A',
        '-d',
        f'sql:{tmp_path / "nssdb"}',
        '-n',
        linux_proxy_helper.NSS_CERT_NICKNAME,
        '-t',
        'C,,',
        '-i',
        str(tmp_path / 'ca.crt'),
    ]


def test_install_ca_into_nss_db_skips_when_already_current(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []
    ca = tmp_path / 'ca.crt'
    ca.write_text(
        '-----BEGIN CERTIFICATE-----\ncurrent\n-----END CERTIFICATE-----\n',
        encoding='utf-8',
    )

    class Result:
        returncode = 0
        stdout = '-----BEGIN CERTIFICATE-----\ncurrent\n-----END CERTIFICATE-----\n'
        stderr = ''

    def fake_run(args: list[str], **kwargs: object) -> Result:
        calls.append((args, kwargs))

        return Result()

    monkeypatch.setattr(linux_proxy_helper.subprocess, 'run', fake_run)

    result = _install_ca_into_nss_db(
        '/usr/bin/certutil',
        tmp_path / 'nssdb',
        ca,
    )

    assert result == {'db': str(tmp_path / 'nssdb'), 'ok': True, 'status': 'already_current'}
    assert len(calls) == 1
    assert calls[0][0][:5] == [
        '/usr/bin/certutil',
        '-L',
        '-d',
        f'sql:{tmp_path / "nssdb"}',
        '-n',
    ]


def test_linux_system_ca_needs_install_false_when_current(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ca = tmp_path / 'ca.crt'
    ca.write_bytes(b'current')
    ca_dir = tmp_path / 'system-ca'
    ca_dir.mkdir()
    (ca_dir / linux_proxy_helper.SYSTEM_CA_NAME).write_bytes(b'current')
    monkeypatch.setattr(linux_proxy_helper, 'SYSTEM_CA_DIRS', (ca_dir,))
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _update_ca_certificates_only,
    )

    assert linux_proxy_helper.linux_system_ca_needs_install(ca) is False


def test_linux_system_ca_needs_install_true_when_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ca = tmp_path / 'ca.crt'
    ca.write_bytes(b'current')
    ca_dir = tmp_path / 'system-ca'
    ca_dir.mkdir()
    (ca_dir / linux_proxy_helper.SYSTEM_CA_NAME).write_bytes(b'old')
    monkeypatch.setattr(linux_proxy_helper, 'SYSTEM_CA_DIRS', (ca_dir,))
    monkeypatch.setattr(
        linux_proxy_helper.shutil,
        'which',
        _update_ca_certificates_only,
    )

    assert linux_proxy_helper.linux_system_ca_needs_install(ca) is True


def test_linux_system_ca_needs_install_false_when_store_unsupported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ca = tmp_path / 'ca.crt'
    ca.write_bytes(b'current')
    ca_dir = tmp_path / 'system-ca'
    ca_dir.mkdir()
    (ca_dir / linux_proxy_helper.SYSTEM_CA_NAME).write_bytes(b'old')
    monkeypatch.setattr(linux_proxy_helper, 'SYSTEM_CA_DIRS', (ca_dir,))
    monkeypatch.setattr(linux_proxy_helper.shutil, 'which', _which_none)

    assert linux_proxy_helper.linux_system_ca_needs_install(ca) is False


def test_source_run_finds_the_helper_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(linux_proxy_helper.sys, '_MEIPASS', raising=False)

    helper = linux_proxy_helper._source_helper_path()  # pyright: ignore[reportPrivateUsage]

    assert helper.name == 'linux_proxy_helper_daemon.py'
    assert helper.is_file()
