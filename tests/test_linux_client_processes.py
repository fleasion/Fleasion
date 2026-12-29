"""Matching running Linux Roblox clients to the programs and builds they came from."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from fleasion.utils.linux import client_registry, proc_table
from fleasion.utils.linux.client_keys import LinuxClientKey, LinuxClientRuntime
from fleasion.utils.linux.client_registry import (
    CORDIAL_CLIENT,
    NIGHTCAP_CLIENT,
    LinuxClientInstallation,
    detect_installed_clients,
    find_running_client_starts,
)
from fleasion.utils.linux.clients import stud_relaunch
from fleasion.utils.linux.launch import flatpak_replay

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux clients only')

PROXY = 'http://127.0.0.1:58443'
DELETED = ' (deleted)'


def _program(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'program')
    path.chmod(0o755)
    return path


def _process(
    proc: Path,
    pid: int,
    *,
    comm: str,
    exe: str | Path,
    argv: tuple[str, ...],
    parent: int = 1,
    cgroup: str = '0::/user.slice/app.service',
    player: bool = False,
) -> None:
    process = proc / str(pid)
    process.mkdir(parents=True)
    (process / 'comm').write_text(f'{comm}\n')
    (process / 'exe').symlink_to(exe)
    (process / 'cwd').symlink_to(proc, target_is_directory=True)
    (process / 'cmdline').write_bytes(b''.join(os.fsencode(arg) + b'\0' for arg in argv))
    (process / 'environ').write_bytes(b'LANG=C\0')
    (process / 'cgroup').write_text(f'{cgroup}\n')
    (process / 'maps').write_text('1000-2000 r-xp 0 00:01 1 /game/libroblox.so\n' * player)
    fields = ['S', str(parent), *['0'] * 17, str(pid), *['0'] * 3]
    (process / 'stat').write_text(f'{pid} ({comm}) {" ".join(fields)}')


#
# Clients whose package was updated while they were open
#


def test_replaced_program_is_read_from_a_real_process(tmp_path: Path) -> None:
    sleep = shutil.which('sleep')
    assert sleep is not None
    program = tmp_path / 'mocktail'
    shutil.copy2(sleep, program)
    with subprocess.Popen([str(program), '30'], executable=str(program)) as running:
        try:
            process = Path('/proc') / str(running.pid)
            assert proc_table.process_executable(process) == program
            assert proc_table.runs_executable(process, program)

            _program(tmp_path / 'update').replace(program)
            assert (process / 'exe').readlink().name == f'mocktail{DELETED}'
            assert proc_table.process_executable(process) == program
            assert proc_table.runs_executable(process, program)
            assert not proc_table.runs_executable(process, _program(tmp_path / 'other/mocktail'))
        finally:
            running.kill()


@pytest.mark.parametrize('player', [True, False])
@pytest.mark.parametrize('key', [LinuxClientKey.MOCKTAIL, LinuxClientKey.CORDIAL])
def test_updated_native_client_is_still_running(
    tmp_path: Path, key: LinuxClientKey, player: bool
) -> None:
    if key is LinuxClientKey.CORDIAL:
        executable = _program(tmp_path / 'bin/cordial-shell')
        client = replace(CORDIAL_CLIENT, runtime=LinuxClientRuntime.NATIVE)
        engine = _program(tmp_path / 'bin/cordial-run')
    else:
        executable = engine = _program(tmp_path / 'bin/mocktail')
        client = replace(client_registry.MOCKTAIL_CLIENT, runtime=LinuxClientRuntime.NATIVE)
    installation = LinuxClientInstallation(
        client, client.paths(home=tmp_path, environ={}), executable
    )
    program = engine if player else executable
    proc = tmp_path / 'proc'
    _process(
        proc,
        41,
        comm='Main' if player else program.name,
        exe=f'{program}{DELETED}',
        argv=(str(program),),
        player=player,
    )
    assert find_running_client_starts([installation], proc_root=proc) == {key: 41}

    # Another copy of the client that was updated is still another copy
    elsewhere = _program(tmp_path / 'other' / executable.name)
    _program(elsewhere.with_name(engine.name))
    other = replace(installation, executable=elsewhere)
    assert find_running_client_starts([other], proc_root=proc) == {}


def test_updated_sober_launcher_is_still_running(tmp_path: Path) -> None:
    proc = tmp_path / 'proc'
    _process(
        proc,
        51,
        comm='sober',
        exe=f'/app/bin/sober{DELETED}',
        argv=('sober', '--'),
        cgroup='0::/app-flatpak-org.vinegarhq.Sober-12.scope',
    )
    assert [item.pid for item in client_registry.running_sober_launchers(proc_root=proc)] == [51]


#
# Nightcap's Flatpak once its engine runs
#


def test_nightcap_replay_captures_the_engine_and_not_its_children(tmp_path: Path) -> None:
    proc = tmp_path / 'proc'
    installation = LinuxClientInstallation(
        NIGHTCAP_CLIENT, NIGHTCAP_CLIENT.paths(home=tmp_path, environ={}), Path('/usr/bin/flatpak')
    )
    argv = ('mocktail', '--launch-uri', 'roblox-player:synthetic')

    def start(pid: int, parent: int, scope: int, *, engine: bool) -> None:
        _process(
            proc,
            pid,
            comm='Main' if engine else 'mocktail',
            exe='/app/bin/mocktail',
            argv=argv,
            parent=parent,
            cgroup=f'0::/app-flatpak-{NIGHTCAP_CLIENT.app_id}-{scope}.scope',
            player=engine,
        )

    def capture() -> list[tuple[int, tuple[str, ...]]]:
        return [
            (item.launcher_pid, item.args)
            for item in flatpak_replay.capture_community_flatpak_launches(
                installation, proxy_url=PROXY, proc_root=proc
            )
        ]

    start(70, 1, 5, engine=False)
    launcher = capture()
    assert launcher == [(70, argv[1:])]

    # The launcher becomes the engine, and keeps helpers of the same program
    shutil.rmtree(proc / '70')
    start(70, 1, 5, engine=True)
    start(71, 70, 5, engine=False)
    start(72, 71, 5, engine=False)
    assert capture() == launcher

    start(80, 1, 6, engine=True)
    assert [pid for pid, _args in capture()] == [70, 80]

    # Two unrelated players in one instance can't be told apart
    start(90, 1, 6, engine=True)
    assert capture() == []


#
# Stud in a symlinked folder
#


@pytest.mark.parametrize(
    'linked, target_name',
    [('.local/share', 'share'), ('.local/share/stud', 'stud'), ('.local/share/stud', 'games')],
)
@pytest.mark.parametrize('installed', [True, False])
def test_running_stud_in_a_symlinked_folder_is_stud(
    tmp_path: Path, linked: str, target_name: str, installed: bool
) -> None:
    home = tmp_path / 'home'
    link = home / linked
    target = tmp_path / 'disk' / target_name
    target.mkdir(parents=True)
    link.parent.mkdir(parents=True)
    link.symlink_to(target, target_is_directory=True)

    client = home / '.local/share/stud/client'
    app = client / 'version-abc123/RobloxPlayer.app'
    _program(app / 'Contents/MacOS/RobloxPlayer')
    _program(app / 'Contents/Resources/ssl/cacert.pem')
    (client / 'current').write_text('version-abc123\n')
    stud = _program(home / 'bin/stud')
    rosemary = _program(home / 'libexec/rosemary')
    proc = tmp_path / 'proc'
    _process(proc, 60, comm='stud', exe=stud, argv=(str(stud),))
    _process(proc, 61, comm='Main', exe=rosemary, argv=(str(rosemary), 'run', str(app)), parent=60)

    found = detect_installed_clients(
        home=home,
        environ={},
        proc_root=proc,
        which=lambda name: str(stud) if installed and name == 'stud' else None,
    )
    assert [item.key for item in found] == [LinuxClientKey.STUD]
    assert found[0].stud_command == (str(stud),)
    assert len(client_registry.rosemary_player_sessions(found[0], proc_root=proc)) == 1


def test_updated_stud_still_owns_its_player(tmp_path: Path) -> None:
    app = tmp_path / 'stud/client/version-abc123/RobloxPlayer.app'
    _program(app / 'Contents/MacOS/RobloxPlayer')
    _program(app / 'Contents/Resources/ssl/cacert.pem')
    rosemary = _program(tmp_path / 'rosemary')
    proc = tmp_path / 'proc'
    _process(proc, 60, comm='stud', exe=f'{tmp_path}/bin/stud{DELETED}', argv=('stud',))
    _process(proc, 61, comm='Main', exe=rosemary, argv=(str(rosemary), 'run', str(app)), parent=60)
    session = client_registry.read_rosemary_session(proc / '61')
    assert session is not None
    assert stud_relaunch.stud_launcher_pid(session, proc_root=proc) == 60
