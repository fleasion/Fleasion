"""The cache index survives interrupted and simultaneous writes, and deletions leave nothing behind."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from fleasion.cache import cache_manager as cache_module
from fleasion.cache.cache_manager import CacheManager
from fleasion.cache.export import Exports
from fleasion.cache.export_formats import ExportFormat
from fleasion.cache.loader import AssetLoaderThread
from fleasion.utils.roblox import web

try:
    import resource
except ImportError:
    resource = None

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fleasion.cache.records import AssetRecord
    from fleasion.cache.types import AssetEntry
    from fleasion.proxy.addons.cache_scraper import CacheScraper

OGG = b'OggS\x00\x02' + bytes(32)
LONG_NAME = '漢字' * 60
_WAIT_SECONDS = 5.0


@pytest.fixture(autouse=True)
def _folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_module, 'SCRAPER_CACHE_DIR', tmp_path / 'ScraperCache')
    monkeypatch.setattr(cache_module, 'EXPORTS_DIR', tmp_path / 'Exports')


@pytest.fixture
def manager() -> Iterator[CacheManager]:
    cache = CacheManager()
    yield cache

    # A pending index write must not outlive the test's folder
    timer = cast('threading.Timer | None', cache.__dict__['_index_commit_timer'])
    if timer is not None:
        timer.cancel()


def _reloaded_ids() -> set[str]:
    return {entry['id'] for entry in CacheManager().index['assets'].values()}


#
# Writing the index
#


@pytest.mark.skipif(resource is None, reason='Needs a file size limit')
def test_an_interrupted_write_keeps_the_previous_index(manager: CacheManager) -> None:
    assert manager.store_asset('1', 3, OGG)
    manager.save_index()

    # The disk is full partway through the next write
    assert resource is not None
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    assert manager.store_asset('2', 3, OGG)
    resource.setrlimit(resource.RLIMIT_FSIZE, (64, limits[1]))
    try:
        manager.save_index()
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)

    assert _reloaded_ids() == {'1'}
    assert [path.name for path in manager.cache_dir.iterdir() if path.is_file()] == ['index.json']


def test_the_index_is_complete_at_every_moment_of_simultaneous_writes(
    manager: CacheManager,
) -> None:
    for asset_id in range(200):
        manager.index['assets'][f'3_{asset_id}'] = _entry(str(asset_id))
    manager.save_index()
    done = threading.Event()
    broken: list[str] = []

    def read() -> None:
        while not done.is_set():
            try:
                json.loads(manager.index_file.read_text(encoding='utf-8'))
            except ValueError as exc:
                broken.append(str(exc))

    def write() -> None:
        for _ in range(40):
            manager.save_index()

    reader = threading.Thread(target=read)
    writers = [threading.Thread(target=write) for _ in range(4)]
    for thread in (reader, *writers):
        thread.start()
    for thread in writers:
        thread.join()
    done.set()
    reader.join()

    assert broken == []
    assert len(_reloaded_ids()) == 200


@pytest.mark.parametrize('content', [b'{"assets": {"3_1": ', b'[]', b'{}', b'\xff\xfe'])
def test_an_unreadable_index_is_kept_aside(content: bytes) -> None:
    folder = cache_module.SCRAPER_CACHE_DIR
    folder.mkdir()
    (folder / 'index.json').write_bytes(content)

    fresh = CacheManager()
    fresh.save_index()

    assert fresh.index['assets'] == {}
    (kept,) = folder.glob('index.json.unreadable-*')
    assert kept.read_bytes() == content


def test_a_second_unreadable_index_keeps_the_first(manager: CacheManager) -> None:
    contents = {b'first damaged index', b'second damaged index'}
    for content in contents:
        manager.index_file.write_bytes(content)
        assert _reloaded_ids() == set()

    kept = manager.cache_dir.glob('index.json.unreadable*')
    assert {path.read_bytes() for path in kept} == contents


def _refuse_index_writes(patch: pytest.MonkeyPatch, index_file: Path) -> None:
    replace = Path.replace

    def fake_replace(path: Path, target: Path) -> Path:
        if target == index_file:
            raise PermissionError
        return replace(path, target)

    patch.setattr(Path, 'replace', fake_replace)


def _wait_for_ids(expected: set[str]) -> bool:
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        if _reloaded_ids() == expected:
            return True
        time.sleep(0.02)
    return False


def _store(manager: CacheManager) -> None:
    assert manager.store_asset('3', 3, OGG)


def _delete(manager: CacheManager) -> None:
    assert manager.delete_asset('2', 3)


def _save(manager: CacheManager) -> None:
    manager.index['assets']['3_3'] = _entry('3')
    manager.save_index()


@pytest.mark.parametrize(
    'change, expected', [(_store, {'1', '2', '3'}), (_delete, {'1'}), (_save, {'1', '2', '3'})]
)
def test_a_failed_index_write_is_tried_again(
    manager: CacheManager,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[CacheManager], None],
    expected: set[str],
) -> None:
    monkeypatch.setattr(cache_module, '_SAVE_RETRY_SECONDS', 0.1, raising=False)
    for asset_id in ('1', '2'):
        assert manager.store_asset(asset_id, 3, OGG)
    manager.save_index()

    with monkeypatch.context() as patch:
        _refuse_index_writes(patch, manager.index_file)
        change(manager)

        # Longer than the delay before the first try
        time.sleep(0.7)
    assert _reloaded_ids() == {'1', '2'}

    assert _wait_for_ids(expected)


def test_flushing_writes_what_is_pending_and_tells_whether_it_worked(
    manager: CacheManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert manager.flush_index()
    assert not manager.index_file.exists()

    assert manager.store_asset('1', 3, OGG)
    with monkeypatch.context() as patch:
        _refuse_index_writes(patch, manager.index_file)
        assert not manager.flush_index()
        assert not manager.flush_index()
    assert manager.flush_index()

    assert _reloaded_ids() == {'1'}
    assert manager.__dict__['_index_commit_timer'] is None


def _refuse_index_reads(patch: pytest.MonkeyPatch, times: int | None = None) -> None:
    read_bytes = Path.read_bytes
    left = times

    def fake_read_bytes(path: Path) -> bytes:
        nonlocal left
        if path.name == 'index.json' and left != 0:
            left = None if left is None else left - 1
            raise PermissionError
        return read_bytes(path)

    patch.setattr(Path, 'read_bytes', fake_read_bytes)


def test_a_brief_lock_on_the_index_is_waited_for(
    manager: CacheManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert manager.store_asset('1', 3, OGG)
    manager.save_index()

    _refuse_index_reads(monkeypatch, times=1)

    assert _reloaded_ids() == {'1'}


def test_an_index_that_cannot_be_read_for_now_is_not_saved_over(
    manager: CacheManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert manager.store_asset('1', 3, OGG)
    manager.save_index()
    saved = manager.index_file.read_bytes()

    with monkeypatch.context() as patch:
        _refuse_index_reads(patch)
        later = CacheManager()
        assert later.store_asset('2', 3, OGG)
        assert not later.flush_index()
    assert manager.index_file.read_bytes() == saved
    assert list(manager.cache_dir.glob('index.json.unreadable*')) == []

    # The next write after it can be read again keeps both
    assert later.flush_index()
    assert _reloaded_ids() == {'1', '2'}


def test_the_newest_of_two_overlapping_index_writes_is_kept(
    manager: CacheManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    json_dumps = cache_module.json_dumps
    writing, release = threading.Event(), threading.Event()

    def slow_first_dump(index: object, **options: int) -> str:
        text = json_dumps(index, **options)
        if not writing.is_set():
            writing.set()
            assert release.wait(_WAIT_SECONDS)
        return text

    def save_another() -> None:
        manager.index['assets']['3_2'] = _entry('2')
        manager.save_index()

    monkeypatch.setattr(cache_module, 'json_dumps', slow_first_dump)
    manager.index['assets']['3_1'] = _entry('1')
    older = threading.Thread(target=manager.save_index)
    newer = threading.Thread(target=save_another)
    older.start()
    assert writing.wait(_WAIT_SECONDS)
    newer.start()
    newer.join(0.2)
    release.set()
    for thread in (older, newer):
        thread.join(_WAIT_SECONDS)

    assert _reloaded_ids() == {'1', '2'}


def _entry(asset_id: str) -> AssetEntry:
    return {
        'id': asset_id,
        'type': 3,
        'type_name': 'Audio',
        'url': '',
        'size': 0,
        'compressed': False,
        'hash': '',
        'cached_at': '',
        'metadata': {},
    }


#
# Deleting
#


def test_a_deleted_asset_is_no_longer_returned(manager: CacheManager) -> None:
    assert manager.store_asset('1', 3, OGG)
    assert manager.get_asset('1', 3) == OGG

    assert manager.delete_asset('1', 3)

    assert manager.get_asset('1', 3) is None


def test_clearing_copes_with_assets_stored_meanwhile(manager: CacheManager) -> None:
    class _Entry(dict[str, object]):
        """An entry whose every look finds that another thread added one more."""

        def __getitem__(self, key: str) -> object:
            manager.index['assets'][f'3_{len(manager.index["assets"])}'] = _entry('later')
            return super().__getitem__(key)

    manager.index['assets']['3_0'] = cast('AssetEntry', _Entry(_entry('0')))

    assert manager.clear_cache() == 1


def test_deletions_reach_the_scraper(manager: CacheManager) -> None:
    forgotten: list[list[tuple[str, int]]] = []

    class _Scraper:
        def forget_assets(self, assets: list[tuple[str, int]]) -> None:
            forgotten.append(assets)

    manager.set_scraper(cast('CacheScraper', _Scraper()))
    for asset_id in ('1', '2', '3'):
        assert manager.store_asset(asset_id, 3, OGG)

    assert manager.delete_assets_batch([('1', 3), ('2', 3)]) == (2, 0)
    assert manager.delete_asset('3', 3)

    assert forgotten == [[('1', 3), ('2', 3)], [('3', 3)]]


#
# Loading and exporting
#


def test_an_asset_that_could_not_be_saved_counts_as_failed(
    manager: CacheManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    def download(*_args: object, **_kwargs: object) -> tuple[bytes, int]:
        return OGG, 200

    monkeypatch.setattr(web, 'download_asset', download)

    # A file where the type's folder belongs makes every save fail
    (manager.cache_dir / 'Image').write_bytes(b'')
    loader = AssetLoaderThread([1], manager)
    download_one = cast('Callable[[str, str | None], bool]', loader.__getattribute__('_download_one'))

    assert not download_one('1', None)


@pytest.mark.parametrize('naming', [['name', 'id', 'hash'], ['name']])
def test_a_long_name_exports_within_the_file_name_limit(
    naming: list[str], manager: CacheManager
) -> None:
    class _Config:
        export_naming = naming

    manager.app_config = _Config()
    assert manager.store_asset('123456789', 3, OGG)

    path = manager.export_asset('123456789', 3, ExportFormat.AUDIO, LONG_NAME)

    assert path is not None
    assert path.read_bytes() == OGG
    assert path.name.startswith(LONG_NAME[:40])
    assert ('123456789' in path.name) == ('id' in naming)


def test_a_long_name_copies_within_the_file_name_limit(
    manager: CacheManager, tmp_path: Path
) -> None:
    assert manager.store_asset('1', 3, OGG)
    exports = Exports(manager, lambda _asset_id: LONG_NAME)

    path = exports.copy_file(cast('AssetRecord', manager.get_asset_info('1', 3)), tmp_path)

    assert path is not None
    assert path.read_bytes() == OGG
    assert path.name.startswith(LONG_NAME[:40])


def test_ascii_names_export_as_before(manager: CacheManager) -> None:
    class _Config:
        export_naming = ('name',)

    manager.app_config = _Config()
    assert manager.store_asset('1', 3, OGG)

    path = manager.export_asset('1', 3, ExportFormat.AUDIO, 'a' * 130)

    assert path is not None
    assert path.name == f'{"a" * 100}.ogg'
