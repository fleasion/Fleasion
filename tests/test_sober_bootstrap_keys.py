"""Safety and restoration of Sober's native TLS key-log override."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from libfleasion.keyscan import Secrets, StopToken

from fleasion.proxy.transport.splice_keys import KeyProvider
from fleasion.utils.linux import desktop as platform_linux
from fleasion.utils.linux.clients import sober_bootstrap_keys
from fleasion.utils.linux.client_keys import LinuxClientKey


def _flatpak_path(_name: str) -> str:
    return '/usr/bin/flatpak'


def _private_files(tmp_path: Path) -> tuple[Path, Path]:
    runtime = tmp_path / 'runtime'
    runtime.mkdir(mode=0o700)
    return runtime / '.fleasion-native-tls.keys', tmp_path / 'state.json'


def test_native_sober_keylog_lifecycle_does_not_touch_unrelated_files(tmp_path: Path) -> None:
    keylog, marker = _private_files(tmp_path)
    unrelated = tmp_path / 'user-file'
    unrelated.write_text('keep')
    prior: sober_bootstrap_keys.KeylogOverrideState = {
        'previous_present': True, 'previous_value': '/old/keys',
    }
    assert sober_bootstrap_keys.arm(keylog, marker, prior)
    assert keylog.is_file()
    assert keylog.stat().st_mode & 0o777 == 0o600
    assert marker.stat().st_mode & 0o777 == 0o600
    assert sober_bootstrap_keys.restore_option(keylog, marker) == '--env=SSLKEYLOGFILE=/old/keys'
    keylog.write_text('synthetic-keylog-only')
    assert sober_bootstrap_keys.clear(keylog, marker)
    assert not keylog.exists()
    assert not marker.exists()
    assert unrelated.read_text() == 'keep'


def test_native_sober_keylog_rejects_symlinks_and_wrong_ownership(tmp_path: Path) -> None:
    keylog, marker = _private_files(tmp_path)
    user_file = tmp_path / 'user-file'
    user_file.write_text('must-not-truncate')
    keylog.symlink_to(user_file)
    assert not sober_bootstrap_keys.arm(
        keylog, marker, {'previous_present': False, 'previous_value': ''}
    )
    assert user_file.read_text() == 'must-not-truncate'
    assert not marker.exists()
    keylog.unlink()
    keylog.parent.chmod(0o755)
    assert not sober_bootstrap_keys.arm(
        keylog, marker, {'previous_present': False, 'previous_value': ''}
    )
    assert not marker.exists()


def test_native_sober_keylog_refuses_malformed_ownership_state(tmp_path: Path) -> None:
    keylog, marker = _private_files(tmp_path)
    marker.write_text('not-json')
    with pytest.raises(ValueError):
        sober_bootstrap_keys.restore_option(keylog, marker)
    assert not sober_bootstrap_keys.clear(keylog, marker)
    assert marker.exists()


@pytest.mark.parametrize('own_path', [False, True])
def test_only_another_path_counts_as_the_users_setting(tmp_path: Path, own_path: bool) -> None:
    """Flatpak leaves a blank value behind, and a lost record leaves Fleasion's own path."""
    keylog, marker = _private_files(tmp_path)
    value = str(keylog) if own_path else ''
    previous = sober_bootstrap_keys.previous_keylog_override(
        f'[Environment]\nSSLKEYLOGFILE={value}\n', keylog
    )
    assert previous == {'previous_present': False, 'previous_value': ''}
    assert sober_bootstrap_keys.arm(keylog, marker, previous)
    assert sober_bootstrap_keys.restore_option(keylog, marker) == '--unset-env=SSLKEYLOGFILE'
    assert sober_bootstrap_keys.clear(keylog, marker)

    # Older versions recorded either of them as the user's
    marker.write_text(json.dumps({'previous_present': True, 'previous_value': value}))
    assert sober_bootstrap_keys.restore_option(keylog, marker) == '--unset-env=SSLKEYLOGFILE'


def test_platform_sober_native_keylog_arm_restore_and_crash_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    keylog, marker = _private_files(tmp_path)
    proxy_owner = tmp_path / 'proxy-owner.json'
    calls: list[list[str]] = []
    monkeypatch.setattr(platform_linux, 'SOBER_NATIVE_KEYLOG_OVERRIDE_STATE', marker)
    monkeypatch.setattr(platform_linux, 'LINUX_PROXY_OVERRIDE_STATE', proxy_owner)
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(sober_bootstrap_keys, 'native_keylog_path', lambda: keylog)
    monkeypatch.setattr(platform_linux.shutil, 'which', _flatpak_path)

    def fake_run(command: list[str], **_kwargs: object) -> object:
        calls.append(command)
        output = '[Environment]\nSSLKEYLOGFILE=/existing/user/keylog\n' if '--show' in command else ''
        return platform_linux.subprocess.CompletedProcess(command, 0, output, '')

    monkeypatch.setattr(platform_linux, '_standard_user_run', fake_run)
    assert platform_linux.set_linux_client_env_proxy_override(
        'http://127.0.0.1:58443', client_key=LinuxClientKey.SOBER, sober_native_keylog=True
    )
    assert keylog.stat().st_mode & 0o777 == 0o600
    assert marker.exists()
    assert f'--env=SSLKEYLOGFILE={keylog}' in calls[1]
    assert json.loads(proxy_owner.read_text())['client'] == 'sober'
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    assert platform_linux.recover_stale_linux_client_env_proxy_override()
    assert '--env=SSLKEYLOGFILE=/existing/user/keylog' in calls[-1]
    assert not keylog.exists()
    assert not marker.exists()
    assert not proxy_owner.exists()


class _SoberOverride:
    """Flatpak's override for Sober, holding only the key log setting."""

    def __init__(self, value: str) -> None:
        self.value = value

    def run(self, command: list[str], **_kwargs: object) -> object:
        for option in command:
            if option.startswith('--env=SSLKEYLOGFILE='):
                self.value = option.removeprefix('--env=SSLKEYLOGFILE=')
            elif option == '--unset-env=SSLKEYLOGFILE':
                self.value = ''
        shown = f'[Environment]\nSSLKEYLOGFILE={self.value}\n' if '--show' in command else ''
        return platform_linux.subprocess.CompletedProcess(command, 0, shown, '')


@pytest.fixture
def sober(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    keylog, marker = _private_files(tmp_path)
    monkeypatch.setattr(platform_linux, 'SOBER_NATIVE_KEYLOG_OVERRIDE_STATE', marker)
    monkeypatch.setattr(platform_linux, 'LINUX_PROXY_OVERRIDE_STATE', tmp_path / 'owner.json')
    monkeypatch.setattr(platform_linux, 'SOBER_FLATPAK_ROOT', tmp_path)
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(sober_bootstrap_keys, 'native_keylog_path', lambda: keylog)
    monkeypatch.setattr(platform_linux.shutil, 'which', _flatpak_path)
    return keylog, marker


@pytest.mark.parametrize('env_proxy', [False, True])
def test_a_setting_left_behind_is_taken_over_and_then_removed(
    sober: tuple[Path, Path], env_proxy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    keylog, marker = sober
    keylog.write_text('left behind\n', encoding='ascii')
    keylog.chmod(0o644)
    override = _SoberOverride(str(keylog))
    monkeypatch.setattr(platform_linux, '_standard_user_run', override.run)

    if env_proxy:
        assert platform_linux.set_linux_client_env_proxy_override(
            'http://127.0.0.1:58443', client_key=LinuxClientKey.SOBER, sober_native_keylog=True
        )
    else:
        assert platform_linux.arm_sober_native_keylog_override()
    assert override.value == str(keylog)
    assert keylog.stat().st_mode & 0o777 == 0o600
    assert marker.exists()

    if env_proxy:
        assert platform_linux.clear_linux_client_env_proxy_override(client_key='sober')
    else:
        assert platform_linux.clear_sober_native_keylog_override()
    assert override.value == ''
    assert not keylog.exists()
    assert not marker.exists()


@pytest.mark.parametrize('armed_for', [None, 'sober', 'nightcap'])
def test_starting_turns_off_a_key_log_without_a_record(
    sober: tuple[Path, Path], armed_for: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keylog, _marker = sober
    keylog.write_text('left behind\n', encoding='ascii')
    override = _SoberOverride(str(keylog))
    monkeypatch.setattr(platform_linux, '_standard_user_run', override.run)
    if armed_for is not None:
        (tmp_path / 'owner.json').write_text(json.dumps({'client': armed_for}))

    assert platform_linux.recover_stale_linux_client_env_proxy_override()
    assert override.value == ''
    assert not keylog.exists()


def test_starting_keeps_the_users_own_key_log(
    sober: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    del sober
    override = _SoberOverride('/another/keylog')
    monkeypatch.setattr(platform_linux, '_standard_user_run', override.run)
    assert platform_linux.recover_stale_linux_client_env_proxy_override()
    assert override.value == '/another/keylog'


def test_a_file_in_the_way_is_kept_when_the_user_has_their_own_key_log(
    sober: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    keylog, marker = sober
    keylog.write_text('unknown\n', encoding='ascii')
    override = _SoberOverride('/another/keylog')
    monkeypatch.setattr(platform_linux, '_standard_user_run', override.run)
    assert not platform_linux.arm_sober_native_keylog_override()
    assert keylog.read_text(encoding='ascii') == 'unknown\n'
    assert override.value == '/another/keylog'
    assert not marker.exists()


def test_platform_sober_keylog_override_failure_cleans_private_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    keylog, marker = _private_files(tmp_path)
    monkeypatch.setattr(platform_linux, 'SOBER_NATIVE_KEYLOG_OVERRIDE_STATE', marker)
    monkeypatch.setattr(platform_linux, 'LINUX_PROXY_OVERRIDE_STATE', tmp_path / 'proxy-owner.json')
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(sober_bootstrap_keys, 'native_keylog_path', lambda: keylog)
    monkeypatch.setattr(platform_linux.shutil, 'which', _flatpak_path)

    def fake_run(command: list[str], **_kwargs: object) -> object:
        return platform_linux.subprocess.CompletedProcess(
            command, 0 if '--show' in command else 1, '', 'failed'
        )

    monkeypatch.setattr(platform_linux, '_standard_user_run', fake_run)
    assert not platform_linux.set_linux_client_env_proxy_override(
        'http://127.0.0.1:58443', client_key=LinuxClientKey.SOBER, sober_native_keylog=True
    )
    assert not keylog.exists()
    assert not marker.exists()


def test_native_keylog_splice_provider_reads_bootstrap_and_android_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.proxy.transport import splice_keys

    native = b'\xa1' * 32
    android = b'\xb2' * 32
    label = 'CLIENT_TRAFFIC_SECRET_0'
    path = tmp_path / 'sober.keylog'
    path.write_text(f'{label} {native.hex()} {"c3" * 32}\n')
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(splice_keys, 'find_sober_pid', lambda: calls.append(('find', None)) or 23)

    def read_android(pid: int, **kwargs: object) -> SimpleNamespace:
        calls.append(('scan', pid))
        assert kwargs['client_random'] == (android,)
        return SimpleNamespace(secrets={android: Secrets({label: bytes.fromhex('d4' * 32)})}, skipped=None)

    monkeypatch.setattr(splice_keys, 'scan_sober', read_android)
    provider = KeyProvider(linux_client_key=LinuxClientKey.SOBER, sober_native_keylog=path)
    assert provider._read((native,), StopToken())[native][label] == bytes.fromhex('c3' * 32)  # pyright: ignore[reportPrivateUsage]
    assert calls == []
    assert provider._read((android,), StopToken())[android][label] == bytes.fromhex('d4' * 32)  # pyright: ignore[reportPrivateUsage]
    assert calls == [('find', None), ('scan', 23)]
    provider.clear()


def test_hosts_keylog_only_changes_sslkeylogfile_and_restores_previous_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosts mode may enable native Sober logging, but not Env Proxy."""
    keylog, marker = _private_files(tmp_path)
    ownership = tmp_path / 'env-owner.json'
    calls: list[list[str]] = []
    monkeypatch.setattr(platform_linux, 'SOBER_NATIVE_KEYLOG_OVERRIDE_STATE', marker)
    monkeypatch.setattr(platform_linux, 'LINUX_PROXY_OVERRIDE_STATE', ownership)
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(sober_bootstrap_keys, 'native_keylog_path', lambda: keylog)
    monkeypatch.setattr(platform_linux.shutil, 'which', _flatpak_path)

    def run(cmd: list[str], **_kwargs: object) -> object:
        calls.append(cmd)
        value = (
            '[Environment]\nSSLKEYLOGFILE=/existing/custom/keys\nHTTP_PROXY=http://existing.proxy\n'
            if '--show' in cmd else ''
        )
        return platform_linux.subprocess.CompletedProcess(cmd, 0, value, '')

    monkeypatch.setattr(platform_linux, '_standard_user_run', run)
    assert platform_linux.arm_sober_native_keylog_override()
    assert keylog.is_file() and keylog.stat().st_mode & 0o777 == 0o600
    assert marker.exists() and not ownership.exists()
    assert calls[1] == [
        '/usr/bin/flatpak', 'override', '--user',
        f'--env=SSLKEYLOGFILE={keylog}', 'org.vinegarhq.Sober',
    ]
    assert platform_linux.clear_sober_native_keylog_override()
    assert calls[-1] == [
        '/usr/bin/flatpak', 'override', '--user',
        '--env=SSLKEYLOGFILE=/existing/custom/keys', 'org.vinegarhq.Sober',
    ]
    assert not marker.exists() and not keylog.exists()
    assert not ownership.exists()


def test_hosts_keylog_failed_override_discards_only_new_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keylog, marker = _private_files(tmp_path)
    monkeypatch.setattr(platform_linux, 'SOBER_NATIVE_KEYLOG_OVERRIDE_STATE', marker)
    monkeypatch.setattr(sober_bootstrap_keys, 'native_keylog_path', lambda: keylog)
    monkeypatch.setattr(platform_linux.shutil, 'which', _flatpak_path)

    def run(cmd: list[str], **_kwargs: object) -> object:
        return platform_linux.subprocess.CompletedProcess(
            cmd, 0 if '--show' in cmd else 1, '', 'access denied'
        )

    monkeypatch.setattr(platform_linux, '_standard_user_run', run)
    assert not platform_linux.arm_sober_native_keylog_override()
    assert not keylog.exists() and not marker.exists()


def test_hosts_keylog_crash_recovery_does_not_reset_http_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keylog, marker = _private_files(tmp_path)
    assert sober_bootstrap_keys.arm(
        keylog, marker,
        {'previous_present': False, 'previous_value': ''},
    )
    ownership = tmp_path / 'env-owner.json'
    commands: list[list[str]] = []
    monkeypatch.setattr(platform_linux, 'SOBER_NATIVE_KEYLOG_OVERRIDE_STATE', marker)
    monkeypatch.setattr(platform_linux, 'LINUX_PROXY_OVERRIDE_STATE', ownership)
    monkeypatch.setattr(platform_linux, '_active_linux_proxy_client_key', None)
    monkeypatch.setattr(sober_bootstrap_keys, 'native_keylog_path', lambda: keylog)
    monkeypatch.setattr(platform_linux.shutil, 'which', _flatpak_path)

    def run(cmd: list[str], **_kwargs: object) -> object:
        commands.append(cmd)
        return platform_linux.subprocess.CompletedProcess(cmd, 0, '', '')

    monkeypatch.setattr(platform_linux, '_standard_user_run', run)
    assert platform_linux.recover_stale_linux_client_env_proxy_override()
    assert commands == [
        ['/usr/bin/flatpak', 'override', '--user', '--unset-env=SSLKEYLOGFILE',
         'org.vinegarhq.Sober'],
    ]
    assert not marker.exists() and not keylog.exists()
