import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Never, cast

import pytest

from tests.proxy_fakes import attach_runtime
from fleasion.proxy import master as proxy_master
from fleasion.proxy.system import host_os
from fleasion.proxy.system import hosts_file as hosts_file_module

type ErrorDetails = dict[str, object]


def _write_hosts_file(content: str) -> None:
    callback = cast('Callable[[str], None]', hosts_file_module.__dict__['_write_hosts_file'])
    callback(content)


def _add_hosts_entries(hosts: set[str], details: ErrorDetails | None = None) -> bool:
    callback = cast(
        'Callable[[set[str], ErrorDetails | None], bool]',
        hosts_file_module.__dict__['add_hosts_entries'],
    )
    return callback(hosts, details)


def _verify_hosts_entries(hosts: set[str], details: ErrorDetails | None = None) -> bool:
    callback = cast(
        'Callable[[set[str], ErrorDetails | None], bool]',
        hosts_file_module.__dict__['verify_hosts_entries'],
    )
    return callback(hosts, details)


def _remove_hosts_entries(hosts: set[str], details: ErrorDetails | None = None) -> bool:
    callback = cast(
        'Callable[[set[str], ErrorDetails | None], bool]',
        hosts_file_module.__dict__['remove_hosts_entries'],
    )
    return callback(hosts, details)


def _record_log(values: list[tuple[str, str]]) -> Callable[[str, str], None]:
    def record(category: str, message: str) -> None:
        values.append((category, message))

    return record


def _fail_read_text(*_args: object, **_kwargs: object) -> Never:
    msg = 'oversized file was read'
    raise AssertionError(msg)


def test_proxy_master_reports_only_active_managed_hosts_intercepts() -> None:
    proxy = proxy_master.ProxyMaster.__new__(proxy_master.ProxyMaster)
    attach_runtime(proxy)
    state = vars(proxy)
    state['_lock'] = threading.Lock()
    state['_running'] = True
    state['_hosts_installed'] = True
    state['_active_intercept_hosts'] = {'gamejoin.roblox.com'}

    assert proxy.hosts_intercepts_host('GAMEJOIN.ROBLOX.COM.')
    assert not proxy.hosts_intercepts_host('apis.roblox.com')

    state['_hosts_installed'] = False
    assert not proxy.hosts_intercepts_host('gamejoin.roblox.com')

    state['_hosts_installed'] = True
    state['_running'] = False
    assert not proxy.hosts_intercepts_host('gamejoin.roblox.com')


def test_windows_hosts_writer_creates_missing_immediate_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_root = tmp_path / 'SystemRoot'
    drivers_dir = hosts_root / 'System32' / 'drivers'
    drivers_dir.mkdir(parents=True)
    hosts_file = drivers_dir / 'etc' / 'hosts'

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)

    _write_hosts_file('127.0.0.1 assetdelivery.roblox.com\n')

    assert hosts_file.parent.is_dir()
    assert hosts_file.read_text(encoding='utf-8') == '127.0.0.1 assetdelivery.roblox.com\n'


def test_windows_hosts_entries_include_ipv4_and_ipv6_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text('127.0.0.1 localhost\n', encoding='utf-8')
    logs: list[tuple[str, str]] = []

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_ACTIVE_LOOPBACK_IPS', None)
    monkeypatch.setattr(proxy_master.log_buffer, 'log', _record_log(logs))

    assert _add_hosts_entries({'assetdelivery.roblox.com'})
    content = hosts_file.read_text(encoding='utf-8')

    assert '127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry' in content
    assert '::1 assetdelivery.roblox.com # Fleasion proxy entry' in content
    assert _verify_hosts_entries({'assetdelivery.roblox.com'})


def test_hosts_cleanup_removes_ipv4_and_ipv6_loopback_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text(
        '127.0.0.1 localhost\n'
        '127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry\n'
        '::1 assetdelivery.roblox.com # Fleasion proxy entry\n'
        '::1 gamejoin.roblox.com\n',
        encoding='utf-8',
    )

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)

    assert _remove_hosts_entries({'assetdelivery.roblox.com', 'gamejoin.roblox.com'})
    content = hosts_file.read_text(encoding='utf-8')

    assert 'assetdelivery.roblox.com' not in content
    assert 'gamejoin.roblox.com' not in content
    assert '127.0.0.1 localhost' in content


def test_stale_hosts_detection_is_read_only_and_scoped_to_fleasion_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text(
        '127.0.0.1 localhost\n'
        '127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry\n'
        '127.0.0.1 unrelated.example\n',
        encoding='utf-8',
    )

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)

    assert hosts_file_module.has_stale_hosts_entries({'assetdelivery.roblox.com'})
    assert hosts_file.read_text(encoding='utf-8').count('Fleasion proxy entry') == 1


def test_stale_hosts_detection_ignores_unrelated_loopback_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text('127.0.0.1 unrelated.example\n', encoding='utf-8')

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)

    assert not hosts_file_module.has_stale_hosts_entries({'assetdelivery.roblox.com'})


def test_hosts_writer_removes_only_voidstrap_gu_acc_entries_for_requested_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text(
        '128.116.54.3 assetdelivery.roblox.com #gu_acc\n'
        '#gu_acc127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry\n'
        '128.116.54.3 unrelated.example #gu_acc\n',
        encoding='utf-8',
    )

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_ACTIVE_LOOPBACK_IPS', None)

    assert _add_hosts_entries({'assetdelivery.roblox.com'})
    content = hosts_file.read_text(encoding='utf-8')

    assert '128.116.54.3 assetdelivery.roblox.com #gu_acc' not in content
    assert '#gu_acc127.0.0.1 assetdelivery.roblox.com' not in content
    assert '128.116.54.3 unrelated.example #gu_acc' in content
    assert '127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry' in content
    assert '::1 assetdelivery.roblox.com # Fleasion proxy entry' in content


def test_oversized_hosts_file_is_rejected_before_whole_file_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_bytes(b'\n' * 64)

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 16)
    monkeypatch.setattr(
        Path,
        'read_text',
        _fail_read_text,
    )

    details: ErrorDetails = {}
    assert not _add_hosts_entries({'assetdelivery.roblox.com'}, details)
    assert details['error_code'] == 'hosts_file_too_large'
    assert details['hosts_size_bytes'] == 64


def test_repair_hosts_file_streams_blank_lines_and_preserves_user_mappings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_bytes(
        b'\r\n' * 64
        + b'# VM-managed mapping\r\n'
        + b'10.0.0.2 vm-host\r\n'
        + b'127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry\r\n'
        + b'::1 assetdelivery.roblox.com # Fleasion proxy entry\r\n'
        + b'128.116.54.3 assetdelivery.roblox.com #gu_acc\r\n'
        + b'128.116.54.3 unrelated.example #gu_acc\r\n'
    )

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 100)

    details: ErrorDetails = {}
    assert hosts_file_module.repair_hosts_file({'assetdelivery.roblox.com'}, details)
    repaired = hosts_file.read_bytes()

    assert b'\r\n\r\n' not in repaired
    assert b'# VM-managed mapping\r\n' in repaired
    assert b'10.0.0.2 vm-host\r\n' in repaired
    assert b'assetdelivery.roblox.com' not in repaired
    assert b'128.116.54.3 unrelated.example #gu_acc\r\n' in repaired
    assert details['repair_succeeded'] is True
    assert details['backup_deleted'] is True
    backup_path = cast('str', details['backup_path'])
    assert not Path(backup_path).exists()


def test_repair_hosts_file_preserves_original_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_bytes(
        b'\r\n' * 64
        + b'10.0.0.2 vm-host\r\n'
        + b'127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry\r\n'
    )
    hosts_file.chmod(0o644)
    original_mode = hosts_file.stat().st_mode & 0o777

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 100)

    assert hosts_file_module.repair_hosts_file({'assetdelivery.roblox.com'})
    assert hosts_file.stat().st_mode & 0o777 == original_mode


def test_remove_hosts_entries_repairs_oversized_file_even_if_user_content_remains_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_bytes(
        b'10.0.0.2 vm-host-with-a-long-name\n'
        b'127.0.0.1 assetdelivery.roblox.com # Fleasion proxy entry\n'
    )

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 16)

    assert _remove_hosts_entries({'assetdelivery.roblox.com'})
    content = hosts_file.read_bytes()
    assert b'vm-host-with-a-long-name' in content
    assert b'Fleasion proxy entry' not in content


def test_hosts_writer_rejects_append_that_would_cross_safety_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text('10.0.0.2 vm-host\n', encoding='utf-8')

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_ACTIVE_LOOPBACK_IPS', None)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 40)

    details: ErrorDetails = {}
    assert not _add_hosts_entries({'assetdelivery.roblox.com'}, details)
    assert details['error_code'] == 'hosts_entries_would_exceed_limit'
    assert 'Fleasion proxy entry' not in hosts_file.read_text(encoding='utf-8')


def test_repair_hosts_file_refuses_output_that_remains_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_bytes(b'10.0.0.2 vm-host\n')

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 8)

    details: ErrorDetails = {}
    assert not hosts_file_module.repair_hosts_file({'assetdelivery.roblox.com'}, details)
    assert details['error_code'] == 'hosts_file_repair_failed'
    assert hosts_file.read_bytes() == b'10.0.0.2 vm-host\n'


def test_repair_hosts_file_spills_unterminated_long_lines_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    long_line = b'legitimate-entry-' + (b'x' * (3 * 1024 * 1024))
    hosts_file.write_bytes(long_line)

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 16)

    details: ErrorDetails = {}
    assert hosts_file_module.repair_hosts_file(
        {'assetdelivery.roblox.com'}, details, require_safe_size=False
    )
    assert hosts_file.read_bytes() == long_line
    assert details['repair_output_oversized'] is True


def test_candidate_hosts_overflow_is_not_reported_as_repairable_oversized_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts_file = tmp_path / 'hosts'
    hosts_file.write_text('10.0.0.2 vm-host\n', encoding='utf-8')

    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', hosts_file)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_ACTIVE_LOOPBACK_IPS', None)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_FILE_REPAIR_THRESHOLD_BYTES', 40)

    details: ErrorDetails = {}
    assert not _add_hosts_entries({'assetdelivery.roblox.com'}, details)
    assert details['error_code'] == 'hosts_entries_would_exceed_limit'


def test_windows_disabling_custom_fflags_keeps_other_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / 'hosts'
    original = '127.0.0.1 localhost\n10.0.0.1 vm.example\n'
    path.write_text(original, encoding='utf-8')
    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', path)
    monkeypatch.setattr(host_os, 'IS_WINDOWS', True)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_ACTIVE_LOOPBACK_IPS', None)
    base = set(proxy_master.BASE_INTERCEPT_HOSTS)
    flags = set(proxy_master.CUSTOM_FFLAGS_INTERCEPT_HOSTS)
    assert _add_hosts_entries(base | flags)
    monkeypatch.setattr(host_os, 'use_linux_privileged_helper', lambda: False)
    monkeypatch.setattr(proxy_master.dns, 'flush_dns', lambda: None)
    owner = proxy_master.ProxyMaster.__new__(proxy_master.ProxyMaster)
    vars(owner)['_active_intercept_hosts'] = base | flags
    endpoints: dict[str, list[str]] = {host: [] for host in base}
    upstreams = SimpleNamespace(
        endpoints_for_hosts=lambda _hosts: endpoints.copy(), set_endpoints=lambda _routes: None
    )
    proxy = SimpleNamespace(upstreams=upstreams, intercept=SimpleNamespace(hosts=base | flags))
    refresh = cast(
        'Callable[[set[str], object], None]', getattr(owner, '_refresh_hosts_interception_locked')
    )
    refresh(base, proxy)
    assert vars(owner)['_active_intercept_hosts'] == proxy.intercept.hosts == base
    assert _verify_hosts_entries(base)
    content = path.read_text(encoding='utf-8')
    assert content.startswith(original)
    assert content.count('# Fleasion proxy entry') == 2 * len(base)
    assert all(host not in content for host in flags)

    # Missing upstream information must leave the current routes untouched.
    endpoints.clear()
    refresh({'gamejoin.roblox.com'}, proxy)
    assert vars(owner)['_active_intercept_hosts'] == proxy.intercept.hosts == base
    assert path.read_text(encoding='utf-8') == content

    # A second toggle should repair missing retained entries without duplicating any.
    missing = content.replace('::1 gamejoin.roblox.com # Fleasion proxy entry\n', '')
    path.write_text(missing, encoding='utf-8')
    optional = set(proxy_master.USERNAME_SPOOFER_INTERCEPT_HOSTS)
    assert hosts_file_module.add_hosts_entries(base | optional, removed_hosts=flags)
    assert _verify_hosts_entries(base | optional)
    assert hosts_file_module.add_hosts_entries(base | flags, removed_hosts=optional)
    assert _verify_hosts_entries(base | flags)
    assert path.read_text(encoding='utf-8').count('# Fleasion proxy entry') == 2 * len(base | flags)


def test_live_removal_preserves_unmanaged_lines_and_shared_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / 'hosts'
    user_lines = '127.0.0.1 clientsettings.roblox.com manual.example\n# Fleasion proxy entry\n'
    path.write_text(
        user_lines
        + '127.0.0.1 ClientSettings.Roblox.com gamejoin.roblox.com # Fleasion proxy entry\n',
        encoding='utf-8',
    )
    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', path)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    monkeypatch.setattr(hosts_file_module, '_HOSTS_ACTIVE_LOOPBACK_IPS', ('127.0.0.1',))
    assert hosts_file_module.add_hosts_entries(
        {'gamejoin.roblox.com'}, removed_hosts={'clientsettings.roblox.com'}
    )
    assert path.read_text(encoding='utf-8') == (
        user_lines + '127.0.0.1 gamejoin.roblox.com # Fleasion proxy entry\n'
    )


def test_live_route_conflict_leaves_previous_mappings_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / 'hosts'
    original = '127.0.0.1 apis.roblox.com # Fleasion proxy entry\n10.0.0.1 gamejoin.roblox.com\n'
    path.write_text(original, encoding='utf-8')
    monkeypatch.setattr(hosts_file_module, 'HOSTS_FILE', path)
    monkeypatch.setattr(host_os, 'IS_MACOS', False)
    assert not hosts_file_module.add_hosts_entries(
        {'gamejoin.roblox.com'}, removed_hosts={'apis.roblox.com'}
    )
    assert path.read_text(encoding='utf-8') == original
