from __future__ import annotations

import os
import sys
from types import ModuleType

import pytest

from fleasion import __main__ as entrypoint
from fleasion.app.cli import parse_application_args


def test_main_starts_application(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    app_module = ModuleType('fleasion.app.core')
    app_module.__dict__['run_application'] = lambda: calls.append('application')

    monkeypatch.setattr(entrypoint.sys, 'argv', ['fleasion'])
    monkeypatch.setattr(entrypoint.sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'fleasion.app.core', app_module)

    entrypoint.main()

    assert calls == ['application']


def test_main_drops_the_bundle_paths_before_the_application_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library_paths: list[str | None] = []
    app_module = ModuleType('fleasion.app.core')
    app_module.__dict__['run_application'] = lambda: library_paths.append(
        os.environ.get('LD_LIBRARY_PATH')
    )

    monkeypatch.setattr(entrypoint.sys, 'argv', ['fleasion'])
    monkeypatch.setattr(entrypoint.sys, 'platform', 'linux')
    monkeypatch.setattr(entrypoint.sys, '_MEIPASS', '/bundle', raising=False)
    monkeypatch.setenv('LD_LIBRARY_PATH', '/bundle')
    monkeypatch.setitem(sys.modules, 'fleasion.app.core', app_module)

    entrypoint.main()

    assert library_paths == [None]


def test_main_routes_linux_proxy_helper_without_importing_application(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    helper_module = ModuleType('fleasion.linux_proxy_helper_daemon')
    helper_module.__dict__['main'] = lambda: calls.append('helper')

    monkeypatch.setattr(
        entrypoint.sys,
        'argv',
        ['fleasion', '--linux-proxy-helper', '--backend-port', '8443'],
    )
    monkeypatch.setitem(sys.modules, 'fleasion.linux_proxy_helper_daemon', helper_module)
    monkeypatch.delitem(sys.modules, 'fleasion.app', raising=False)

    entrypoint.main()

    assert calls == ['helper']
    assert entrypoint.sys.argv == ['fleasion', '--backend-port', '8443']
    assert 'fleasion.app' not in sys.modules


def test_main_starts_windows_application_without_numpy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    app_module = ModuleType('fleasion.app.core')
    app_module.__dict__['run_application'] = lambda: calls.append('application')

    monkeypatch.setattr(entrypoint.sys, 'argv', ['fleasion'])
    monkeypatch.setattr(entrypoint.sys, 'platform', 'win32')
    monkeypatch.setitem(sys.modules, 'fleasion.app.core', app_module)
    monkeypatch.delitem(sys.modules, 'numpy', raising=False)

    entrypoint.main()

    assert calls == ['application']
    assert 'numpy' not in sys.modules


def test_application_arguments_ignore_qt_arguments() -> None:
    args = parse_application_args(['--no-dashboard', '--proxy-debug-mode', 'full', '-style', 'Fusion'])

    assert args.no_dashboard is True
    assert args.proxy_debug_mode == 'full'
