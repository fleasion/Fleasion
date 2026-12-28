"""The user's own file comes back after a crash at any step, also when the client was updated."""

from __future__ import annotations

import plistlib
import shutil
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Final, override

import pytest

from fleasion.modifications.font_utils import (
    FAMILIES_REL,
    GENERATED_FAMILIES_MARKER_REL,
    apply_custom_font,
    restore_font_families,
)
from fleasion.modifications.originals import OriginalFile
from fleasion.modifications.platform_targets import client_version_of
from fleasion.modifications.stash_paths import resource_stash_dir

if TYPE_CHECKING:
    from collections.abc import Callable

_MOD: Final = b'our modification'
_OTHER_MOD: Final = b'our other modification'
_ORIGINAL: Final = b'file of the first version'
_UPDATED: Final = b'file of the second version'


class _CrashError(BaseException):
    """Fleasion is killed, so not even its error handling runs."""


class _CrashAt:
    """Ends the program at one of its file operations, before or halfway through it."""

    def __init__(self, patch: pytest.MonkeyPatch, step: int, *, halfway: bool) -> None:
        self._left = step
        self._halfway = halfway
        write_bytes = Path.write_bytes

        def cut_short(path: Path, data: bytes) -> None:
            self._count()
            if self._left < 0:
                if self._halfway:
                    write_bytes(path, data[: len(data) // 2])
                raise _CrashError

        def fake_write_bytes(path: Path, data: bytes) -> int:
            cut_short(path, data)
            return write_bytes(path, data)

        def fake_write_text(path: Path, text: str, encoding: str) -> int:
            cut_short(path, text.encode(encoding))
            return write_bytes(path, text.encode(encoding))

        copy2 = shutil.copy2

        def fake_copy2(source: Path, destination: Path) -> object:
            cut_short(destination, source.read_bytes())
            return copy2(source, destination)

        patch.setattr(Path, 'write_bytes', fake_write_bytes)
        patch.setattr(Path, 'write_text', fake_write_text)
        patch.setattr(shutil, 'copy2', fake_copy2)
        for name in ('unlink', 'replace', 'touch', 'mkdir'):
            self._stop_before(patch, name)

    def _count(self) -> None:
        self._left -= 1

    def _stop_before(self, patch: pytest.MonkeyPatch, name: str) -> None:
        original: Callable[..., object] = getattr(Path, name)

        def operation(path: Path, *args: object, **kwargs: object) -> object:
            self._count()
            if self._left < 0:
                raise _CrashError
            return original(path, *args, **kwargs)

        patch.setattr(Path, name, operation)


class _Client:
    """One file of a client that is updated in place."""

    def __init__(self, folder: Path, original: bytes | None) -> None:
        self.live = folder / 'client' / 'file'
        self.stash = folder / 'stash'
        self.version: str | None = '1'
        self.live.parent.mkdir(parents=True)
        if original is not None:
            self.live.write_bytes(original)

    @property
    def file(self) -> OriginalFile:
        return OriginalFile.with_backup(self.live, self.stash / 'file', self.version)

    def update(self, content: bytes | None) -> None:
        self.version = '2'
        if content is not None:
            self.live.write_bytes(content)

    @property
    def content(self) -> bytes | None:
        return self.live.read_bytes() if self.live.exists() else None

    def leftovers(self) -> list[Path]:
        return list(self.stash.rglob('*')) if self.stash.exists() else []


class _OlderClient(_Client):
    """A client that the released version modified, which kept no note of what it wrote."""

    @override
    def update(self, content: bytes | None) -> None:
        for note in self.stash.glob('*.fleasion-written'):
            note.unlink()
        super().update(content)


def _modified(folder: Path, original: bytes | None) -> _Client:
    client = _Client(folder, original)
    client.file.write(_MOD)
    return client


def _updated(folder: Path, original: bytes | None) -> _Client:
    client = _modified(folder, original)
    client.update(_UPDATED)
    return client


def _kept_by_update(folder: Path, original: bytes | None) -> _Client:
    client = _modified(folder, original)
    client.update(None)
    return client


def _modified_by_older_version(folder: Path, original: bytes | None) -> _Client:
    client = _OlderClient(folder, original)
    client.file.write(_MOD)
    client.update(None)
    return client


def _apply(client: _Client) -> None:
    client.file.write(_OTHER_MOD)


def _restore(client: _Client) -> None:
    client.file.restore()


#
# Crashes
#


@pytest.mark.parametrize('original', [_ORIGINAL, None], ids=['replaced', 'created'])
@pytest.mark.parametrize('halfway', [False, True])
@pytest.mark.parametrize('action', [_apply, _restore])
@pytest.mark.parametrize(
    'prepare, updated',
    [
        (_Client, False),
        (_modified, False),
        (_updated, True),
        (_kept_by_update, False),
        (_modified_by_older_version, False),
    ],
)
@pytest.mark.parametrize('applied_again', [False, True])
def test_a_crash_at_any_step_keeps_the_users_file(  # ruff: ignore[too-many-positional-parameters]
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prepare: Callable[[Path, bytes | None], _Client],
    updated: bool,
    action: Callable[[_Client], None],
    halfway: bool,
    original: bytes | None,
    applied_again: bool,
) -> None:
    expected = _UPDATED if updated else original
    for step in range(50):
        client = prepare(tmp_path / str(step), original)
        crashed = True
        with monkeypatch.context() as patch, suppress(_CrashError):
            _CrashAt(patch, step, halfway=halfway)
            action(client)
            crashed = False

        # The next start may apply everything again before anything is restored
        if applied_again:
            client.file.write(_MOD)
        client.file.restore()

        assert client.content == expected, f'after a crash at step {step}'
        client.file.restore()
        assert client.content == expected

        # Neither a cut-off copy nor a note alone counts as a record
        assert not client.file.recorded
        if not crashed:
            return
    pytest.fail('The action never finished')


def _apply_font(install: Path, stash: Path) -> None:
    apply_custom_font(b'\x00\x01\x00\x00font', [install], stash)


def _restore_font(install: Path, stash: Path) -> None:
    restore_font_families([install], stash)


@pytest.mark.parametrize('halfway', [False, True])
@pytest.mark.parametrize('action', [_apply_font, _restore_font])
@pytest.mark.parametrize('applied_before', [False, True])
def test_a_crash_at_any_step_keeps_the_users_fonts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: Callable[[Path, Path], None],
    halfway: bool,
    applied_before: bool,
) -> None:
    manifest = b'{"faces": [{"assetId": "rbxasset://fonts/a.ttf"}]}'
    for step in range(80):
        install, stash = tmp_path / str(step) / 'install', tmp_path / str(step) / 'stash'
        families = install / FAMILIES_REL
        families.mkdir(parents=True)
        (families / 'Arial.json').write_bytes(manifest)
        if applied_before:
            _apply_font(install, stash)

            # A released version listed the manifest it had created like this
            (families / 'Created.json').write_bytes(manifest)
            listed = resource_stash_dir(stash, install) / GENERATED_FAMILIES_MARKER_REL
            listed.write_text('["Created.json"]', encoding='utf-8')

        crashed = True
        with monkeypatch.context() as patch, suppress(_CrashError):
            _CrashAt(patch, step, halfway=halfway)
            action(install, stash)
            crashed = False
        _restore_font(install, stash)

        files = {path.name: path.read_bytes() for path in install.rglob('*') if path.is_file()}
        assert files == {'Arial.json': manifest}, f'after a crash at step {step}'
        if not crashed:
            return
    pytest.fail('The action never finished')


#
# Updates in place
#


@pytest.mark.parametrize('original', [_ORIGINAL, None], ids=['replaced', 'created'])
@pytest.mark.parametrize('applied_again', [False, True])
def test_the_file_of_an_update_is_the_users_new_original(
    tmp_path: Path, original: bytes | None, applied_again: bool
) -> None:
    client = _updated(tmp_path, original)
    if applied_again:
        client.file.write(_MOD)
        assert client.content == _MOD

    assert client.file.restore()

    assert client.content == _UPDATED
    assert client.leftovers() == []


def test_a_file_another_program_rewrites_is_not_taken_for_an_update(tmp_path: Path) -> None:
    client = _modified(tmp_path, _ORIGINAL)
    client.live.write_bytes(b"a bootstrapper's own modification")

    client.file.write(_MOD)
    client.live.write_bytes(b"a bootstrapper's own modification")
    client.file.restore()

    assert client.content == _ORIGINAL


@pytest.mark.parametrize('note', [b'', b'{"version": "1', b'[]', b'{"version": 1}', b'\xff'])
def test_a_damaged_note_leaves_the_backup_in_charge(tmp_path: Path, note: bytes) -> None:
    client = _updated(tmp_path, _ORIGINAL)
    (written,) = client.stash.glob('*.fleasion-written')
    written.write_bytes(note)

    client.file.restore()

    assert client.content == _ORIGINAL


def test_a_client_without_a_known_version_keeps_no_note(tmp_path: Path) -> None:
    client = _Client(tmp_path, _ORIGINAL)
    client.version = None

    client.file.write(_MOD)
    assert [path.name for path in client.leftovers()] == ['file']

    client.update(_UPDATED)
    client.version = None
    client.file.restore()
    assert client.content == _ORIGINAL


def test_a_refused_write_keeps_no_record_of_an_updated_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _updated(tmp_path, _ORIGINAL)

    def refuse(_path: Path, _data: bytes) -> int:
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'write_bytes', refuse)
        with pytest.raises(PermissionError):
            client.file.write(_MOD)

    assert client.content == _UPDATED
    assert client.leftovers() == []


#
# The version of a client
#


def test_the_version_comes_from_the_app_around_the_resources(tmp_path: Path) -> None:
    resources = tmp_path / 'Roblox.app' / 'Contents' / 'Resources'
    resources.mkdir(parents=True)
    info = resources.parent / 'Info.plist'
    assert client_version_of(resources) is None

    versions: set[str | None] = set()
    for short, build in (('1.0', '1'), ('1.0', '2'), ('1.1', '2')):
        info.write_bytes(
            plistlib.dumps({'CFBundleShortVersionString': short, 'CFBundleVersion': build})
        )
        versions.add(client_version_of(resources))
    assert len(versions) == 3
    assert None not in versions
    assert client_version_of(tmp_path / 'version-0123456789abcdef') is None


@pytest.mark.parametrize(
    'content', [b'', b'<?xml version="1.0"?><plist><dict><key>CF', plistlib.dumps([]), b'\x00']
)
def test_an_unreadable_app_description_has_no_version(tmp_path: Path, content: bytes) -> None:
    resources = tmp_path / 'Contents' / 'Resources'
    resources.mkdir(parents=True)
    (resources.parent / 'Info.plist').write_bytes(content)

    assert client_version_of(resources) is None
