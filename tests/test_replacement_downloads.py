"""Replacement files are only ever found complete, and downloads follow their URL."""

from __future__ import annotations

import threading
from http.client import IncompleteRead
from typing import TYPE_CHECKING

import pytest

from fleasion.cache import conversions
from fleasion.proxy.addons.texture_stripper import scraper, textures
from fleasion.proxy.addons.texture_stripper.animations import AnimationRigs
from libfleasion import animation, mesh, texture
from libfleasion.animation import Rig
from libfleasion.texture import MipmapMode, TextureMap

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_URL = 'https://example.com/file.obj'


class _Remote:
    """A web server's file, which each download writes in two halves."""

    def __init__(self) -> None:
        self.content = b'first version'
        self.error: Exception | None = None
        self.downloads = 0
        self.halfway: Callable[[], None] = lambda: None

    def download(self, _url: str, dest: Path, **_kwargs: object) -> None:
        self.downloads += 1
        content, error = self.content, self.error
        with dest.open('wb') as output:
            output.write(content[: len(content) // 2])
            output.flush()
            self.halfway()
            if error is not None:
                raise error
            output.write(content[len(content) // 2 :])


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Remote:
    server = _Remote()
    monkeypatch.setattr(scraper, 'http_download_to', server.download)
    monkeypatch.setattr(scraper, 'APP_CACHE_DIR', tmp_path)
    monkeypatch.setattr(scraper, '_downloads', {}, raising=False)
    return server


def _join_refreshes() -> None:
    for thread in threading.enumerate():
        if thread.name == 'ReplacementRefresh':
            thread.join(5)


#
# Downloads
#


@pytest.mark.parametrize('error', [RuntimeError('connection lost'), IncompleteRead(b'')])
def test_a_download_that_breaks_off_is_not_kept(
    error: Exception, remote: _Remote, tmp_path: Path
) -> None:
    dest = tmp_path / 'file.obj'
    remote.error = error

    assert not scraper.download_remote_file(_URL, dest, 'test')

    assert list(tmp_path.iterdir()) == []


def test_a_download_in_progress_is_not_served(remote: _Remote, tmp_path: Path) -> None:
    dest = tmp_path / 'file.obj'
    remote.halfway = lambda: seen.append(dest.exists())
    seen: list[bool] = []

    assert scraper.download_remote_file(_URL, dest, 'test')

    assert seen == [False]
    assert dest.read_bytes() == b'first version'


def test_requests_for_one_url_share_its_download(remote: _Remote, tmp_path: Path) -> None:
    dest = tmp_path / 'file.obj'
    halfway, resume = threading.Event(), threading.Event()

    def wait() -> None:
        halfway.set()
        assert resume.wait(5)

    remote.halfway = wait
    results: list[bool] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(scraper.download_remote_file(_URL, dest, 'test'))
        )
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    assert halfway.wait(5)
    resume.set()
    for thread in threads:
        thread.join(5)

    assert results == [True] * 3
    assert remote.downloads == 1


def test_a_dead_url_is_not_tried_again_at_once(
    remote: _Remote, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / 'file.obj'
    now = 1000.0
    monkeypatch.setattr(scraper.time, 'monotonic', lambda: now)
    remote.error = RuntimeError('timed out')
    assert not scraper.download_remote_file(_URL, dest, 'test')

    remote.error = None
    assert not scraper.download_remote_file(_URL, dest, 'test')
    assert remote.downloads == 1

    now += scraper.DOWNLOAD_RETRY_SECONDS
    assert scraper.download_remote_file(_URL, dest, 'test')


def test_an_earlier_download_is_refreshed_once_per_run(remote: _Remote, tmp_path: Path) -> None:
    dest = tmp_path / 'file.obj'
    dest.write_bytes(b'from an earlier run')

    # The earlier copy is served at once, and the new one takes its place
    assert scraper.download_remote_file(_URL, dest, 'test')
    _join_refreshes()
    assert dest.read_bytes() == b'first version'

    remote.content = b'second version'
    assert scraper.download_remote_file(_URL, dest, 'test')
    _join_refreshes()
    assert dest.read_bytes() == b'first version'
    assert remote.downloads == 1


@pytest.mark.parametrize('error', [None, RuntimeError('offline')])
def test_an_unchanged_or_failed_refresh_leaves_the_file_alone(
    error: Exception | None, remote: _Remote, tmp_path: Path
) -> None:
    dest = tmp_path / 'file.obj'
    dest.write_bytes(remote.content)
    before = dest.stat()
    remote.error = error

    assert scraper.download_remote_file(_URL, dest, 'test')
    _join_refreshes()

    # Converted copies are named after the modification time
    assert remote.downloads == 1
    assert dest.stat().st_mtime_ns == before.st_mtime_ns
    assert dest.stat().st_ino == before.st_ino
    assert scraper.download_remote_file(_URL, dest, 'test')


#
# Conversions
#


@pytest.fixture
def _cache_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    cache = tmp_path / 'cache'
    cache.mkdir()
    monkeypatch.setattr(conversions, 'APP_CACHE_DIR', cache)
    monkeypatch.setattr(conversions, 'CONVERTED_MESHES_DIR', cache)
    monkeypatch.setattr(conversions, 'ORM_COMPOSITES_DIR', cache)
    monkeypatch.setattr(textures, 'APP_CACHE_DIR', cache)
    return cache


def _breaks_off(*_args: object, out: Path, **_kwargs: object) -> None:
    out.write_bytes(b'half')
    msg = 'disk full'
    raise OSError(msg)


@pytest.mark.usefixtures('_cache_dir')
@pytest.mark.parametrize('kind', ['obj', 'mesh', 'ktx2', 'orm', 'rig', 'curves'])
def test_a_conversion_that_breaks_off_is_not_kept(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / 'source'
    source.write_bytes(b'version 2.00\n')
    monkeypatch.setattr(mesh, 'to_obj', _breaks_off)
    monkeypatch.setattr(mesh, 'obj_to_mesh', _breaks_off)
    monkeypatch.setattr(texture, 'image_to_ktx2', _breaks_off)
    monkeypatch.setattr(texture, 'composite_orm', _breaks_off)
    monkeypatch.setattr(animation, 'convert_rig', _breaks_off)
    monkeypatch.setattr(animation, 'to_curves', _breaks_off)
    rigs = AnimationRigs(tmp_path / 'cache')

    def convert() -> object:
        match kind:
            case 'obj':
                return conversions.obj_intermediary(source)
            case 'mesh':
                return conversions.mesh_from_obj(source)
            case 'ktx2':
                return conversions.texture_ktx2(source, MipmapMode.COLOR)
            case 'orm':
                return conversions.orm_composite({TextureMap.ROUGHNESS: source})
            case 'rig':
                return rigs.converted(str(source), Rig.R6)
            case _:
                return rigs.converted_curve(str(source), Rig.R6)

    # Animations report failures by returning nothing
    for _ in range(2):
        if kind in {'rig', 'curves'}:
            assert convert() is None
        else:
            with pytest.raises(OSError, match='disk full'):
                convert()
    assert list((tmp_path / 'cache').iterdir()) == []


def test_the_blank_map_is_complete_when_it_appears(
    _cache_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Image:
        def __init__(self, *_args: object) -> None:
            pass

        to_ktx2 = staticmethod(_breaks_off)

    with monkeypatch.context() as patch:
        patch.setattr(texture, 'RgbaImage', _Image)
        assert textures.blank_ktx2_path() is None
        assert textures.blank_ktx2_path() is None
    path = textures.blank_ktx2_path()
    assert path is not None
    assert texture.Ktx2Info.read(_cache_dir / '_blank_texpack.ktx2').level_count == 1


@pytest.mark.usefixtures('_cache_dir')
def test_a_newer_converter_replaces_the_copies_of_the_old_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / 'source'
    source.write_bytes(b'source')
    written: list[Path] = []

    def convert(*_args: object, out: Path, **_kwargs: object) -> None:
        written.append(out)
        out.write_bytes(b'converted')

    for module, name in (
        (animation, 'convert_rig'), (animation, 'to_curves'),
        (mesh, 'obj_to_mesh'), (texture, 'composite_orm'),
    ):  # fmt: skip
        monkeypatch.setattr(module, name, convert)

    def convert_all() -> list[object]:
        # A new instance each time, as after a restart
        rigs = AnimationRigs(tmp_path / 'cache')
        return [
            rigs.converted(str(source), Rig.R6),
            rigs.converted_curve(str(source), Rig.R6),
            conversions.mesh_from_obj(source),
            conversions.orm_composite({TextureMap.ROUGHNESS: source}),
        ]

    old = convert_all()
    assert convert_all() == old
    assert len(written) == 4

    monkeypatch.setattr(animation, 'RIG_VERSION', b'newer')
    monkeypatch.setattr(animation, 'CURVES_VERSION', b'newer')
    monkeypatch.setattr(conversions, '_FILE_MESH_VERSION', 'newer')
    monkeypatch.setattr(conversions, '_ORM_BASELINE_VERSION', 'newer')
    new = convert_all()

    assert len(written) == 8
    assert len({*map(str, old), *map(str, new)}) == 8
