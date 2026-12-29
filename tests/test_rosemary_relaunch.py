"""Exercise the real Linux process handoff without launching installed Roblox."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TypedDict, Unpack

import pytest

from fleasion.utils.linux import desktop as platform_linux
from fleasion.utils.linux.launch import rosemary_interceptor as rosemary_launch_interceptor
from fleasion.utils.linux.client_registry import (
    QUADRA_CLIENT,
    LinuxClientInstallation,
    RosemarySession,
    running_rosemary_players,
)

PROXY = 'http://127.0.0.1:58443'


class _ReplayPopenKwargs(TypedDict):
    executable: str
    env: dict[str, str]
    cwd: Path
    stdin: int
    stdout: int
    stderr: int
    start_new_session: bool


def _wait_for_player(bundle: Path, pid: int) -> RosemarySession:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        for session in running_rosemary_players():
            if session.bundle == bundle and session.pid == pid:
                return session
        time.sleep(0.02)
    msg = 'Disposable Rosemary Player was not detected'
    raise AssertionError(msg)


@pytest.mark.skipif(
    sys.platform != 'linux' or not hasattr(os, 'pidfd_open')
    or not hasattr(signal, 'pidfd_send_signal'),
    reason='Linux pidfds required',
)
def test_implicit_quadra_relaunch_replaces_real_process_and_preserves_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A symlink to Python provides a harmless, executable Rosemary-shaped process
    binary = tmp_path / 'rosemary'
    binary.symlink_to(Path(sys.executable).resolve())
    bundle = tmp_path / '.local/share/quadra/roblox/RobloxPlayer.app'
    exe = bundle / 'Contents/MacOS/RobloxPlayer'
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'test fixture')
    cert = bundle / 'Contents/Resources/ssl/cacert.pem'
    cert.parent.mkdir(parents=True)
    cert.write_text('test fixture')
    (bundle / '__main__.py').write_text('import time\ntime.sleep(60)\n')
    installation = LinuxClientInstallation(
        QUADRA_CLIENT, QUADRA_CLIENT.paths(home=tmp_path), binary, bundle,
    )
    prefix = tmp_path / 'prefix'
    env = {
        key: value for key, value in os.environ.items()
        if key.casefold() not in {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'}
        and not key.startswith(('ROSEMARY_', 'FLEASION_'))
    }
    env.update(
        ROSEMARY_PREFIX=str(prefix),
        ROSEMARY_ENVIRON='CUSTOM_GUEST_SETTING=preserved\nHTTPS_PROXY=old',
        CUSTOM_HOST_SETTING='preserved',
    )
    original = subprocess.Popen(
        [str(binary), str(bundle)], cwd=tmp_path, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    replacements: list[subprocess.Popen[bytes]] = []
    popen = subprocess.Popen
    preparations: list[int] = []

    def spawn(
        command: list[str], **kwargs: Unpack[_ReplayPopenKwargs],
    ) -> subprocess.Popen[bytes]:
        child = popen(command, **kwargs)
        replacements.append(child)
        return child

    def prepare() -> None:
        # The original must already be gone when startup delivery is rearmed
        assert original.poll() == -signal.SIGKILL
        preparations.append(original.pid)

    try:
        _wait_for_player(bundle, original.pid)
        monkeypatch.setattr(platform_linux, 'get_selected_linux_client_installation', lambda: installation)
        monkeypatch.setattr(platform_linux, '_active_rosemary_proxy_url', PROXY)
        monkeypatch.setattr(rosemary_launch_interceptor.subprocess, 'Popen', spawn)
        assert platform_linux.running_rosemary_proxy_status(PROXY) == 'missing'

        # Quadra would take the restart for a crash
        monkeypatch.setattr(platform_linux, 'process_has_ancestor', lambda _process, name: name == 'quadra')
        assert not platform_linux.relaunch_rosemary_with_proxy_env(PROXY, threading.Event(), exe)
        assert original.poll() is None
        monkeypatch.setattr(platform_linux, 'process_has_ancestor', lambda _process, _name: False)

        assert platform_linux.relaunch_rosemary_with_proxy_env(
            PROXY, threading.Event(), exe, before_launch=prepare,
        )
        assert original.wait(timeout=3) == -signal.SIGKILL
        assert preparations == [original.pid]
        assert len(replacements) == 1
        new = replacements[0]
        assert new.pid != original.pid
        assert platform_linux.running_rosemary_proxy_status(PROXY) == 'configured'
        proc = Path('/proc') / str(new.pid)
        new_env = dict(
            entry.split(b'=', 1)
            for entry in (proc / 'environ').read_bytes().split(b'\0')
            if b'=' in entry
        )
        assert new_env[b'ROSEMARY_PREFIX'] == str(prefix).encode()
        assert new_env[b'CUSTOM_HOST_SETTING'] == b'preserved'
        assert b'CUSTOM_GUEST_SETTING=preserved' in new_env[b'ROSEMARY_ENVIRON'].splitlines()
        assert b'HTTPS_PROXY=old' not in new_env[b'ROSEMARY_ENVIRON'].splitlines()
        assert new_env[b'HTTPS_PROXY'] == PROXY.encode()
        assert (proc / 'cmdline').read_bytes().split(b'\0')[:2] == [
            str(binary).encode(), str(bundle).encode(),
        ]
        assert not platform_linux.relaunch_rosemary_with_proxy_env(PROXY, threading.Event(), exe)
        assert len(replacements) == 1
    finally:
        for child in [original, *replacements]:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=3)
