"""The replacement config files in the configs folder, and the maps built from them."""

from __future__ import annotations

import json
from operator import itemgetter
from typing import TYPE_CHECKING, Final

from .json_files import clear_read_only, config_data, load_json_file, write_json
from .replacements import compile_rules, iter_rules, rule_list

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path
    from threading import RLock

    from fleasion.utils.formats.json_types import JsonObject

    from .replacements import FilteredReplacements
    from .types import FileSignature, ReplacementMaps, ReplacementRules, ReplacementsSignature

type FolderSignature = tuple[tuple[str, int, int], ...]

DEFAULT_CONFIG: Final = 'Default'
"""The config every install starts with, and that can't be the last one deleted."""

INVALID_NAME_CHARACTERS: Final = frozenset('\\/:*?"<>|')
"""Characters Windows forbids in file names."""


def file_signature(path: Path) -> FileSignature:
    """The modification time and size of a file, or ``None`` if it can't be read."""
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def scan_config_files(folder: Path) -> tuple[list[str], FolderSignature]:
    """Config names in order, and a signature that changes with any file."""
    folder.mkdir(parents=True, exist_ok=True)
    entries: list[tuple[str, str, int, int]] = []
    for path in folder.glob('*.json'):
        try:
            info = path.stat()
        except OSError:
            continue
        entries.append((path.stem, path.name, info.st_mtime_ns, info.st_size))
    entries.sort(key=itemgetter(0))
    names = [name for name, *_ in entries]
    return names, tuple((filename, mtime, size) for _, filename, mtime, size in entries)


def is_valid_config_name(name: str) -> bool:
    """Whether ``name`` is safe to use as a Windows file name."""
    return bool(name.strip()) and not any(c in name for c in INVALID_NAME_CHARACTERS)


def config_import_destination(path: Path) -> Path:
    """The same path with its final extension normalized to ``.json``."""
    return path.with_suffix('.json') if path.suffix else path.with_name(f'{path.name}.json')


class ConfigProfiles:
    """Config files, cached by file signature so repeated reads skip the disk."""

    file_signature = staticmethod(file_signature)
    """A file's stat signature; an attribute so tests can count the files a lookup reads."""

    def __init__(self, folder: Path, lock: RLock) -> None:
        self.folder = folder
        self._lock = lock

        # Names, refreshed whenever the folder's signature changes
        self._names: list[str] = []
        self._names_signature: FolderSignature | None = None

        # Parsed files, each with the signature it was read at
        self._data: dict[str, tuple[FileSignature, JsonObject]] = {}

        # Compiled maps for one set of enabled configs
        self._compiled_signature: ReplacementsSignature | None = None
        self._compiled: tuple[ReplacementMaps, FilteredReplacements] | None = None
        self._generation = 0

    #
    # Names
    #

    def names(self) -> list[str]:
        names, signature = scan_config_files(self.folder)
        if signature != self._names_signature:
            live = set(names)
            self._data = {name: cached for name, cached in self._data.items() if name in live}
            self._names = names
            self._names_signature = signature
            self.invalidate_replacements()
        return list(self._names)

    def forget_names(self) -> None:
        """Rescan the folder on the next read, after this manager changed it."""
        with self._lock:
            self._names_signature = None
            self.invalidate_replacements()

    def path(self, name: str) -> Path:
        return self.folder / f'{name}.json'

    def ensure_default(self) -> None:
        """Make sure at least one config exists."""
        if not self.names():
            self.save(DEFAULT_CONFIG, {'replacement_rules': []})

    #
    # Files
    #

    def load(self, name: str) -> JsonObject:
        path = self.path(name)
        signature = self.file_signature(path)
        cached = self._data.get(name)
        if cached is not None and cached[0] == signature:
            return cached[1]

        loaded: JsonObject = {'replacement_rules': []}
        if path.exists():
            try:
                clear_read_only(path)
                loaded = config_data(load_json_file(path))
                signature = self.file_signature(path)
            except json.JSONDecodeError, OSError, UnicodeDecodeError:
                pass
        self._data[name] = (signature, loaded)
        return loaded

    def save(self, name: str, data: JsonObject) -> None:
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.path(name)
            clear_read_only(path)
            write_json(path, data)
            self._data[name] = (self.file_signature(path), data)
            self.forget_names()

    def delete(self, name: str) -> None:
        self.path(name).unlink()
        self._data.pop(name, None)
        self.forget_names()

    def rename(self, old: str, new: str) -> None:
        self.path(old).rename(self.path(new))
        if (cached := self._data.pop(old, None)) is not None:
            self._data[new] = (self.file_signature(self.path(new)), cached[1])
        self.forget_names()

    def import_file(self, path: Path) -> Path:
        """Adopt an inspected external config file, giving it a ``.json`` name."""
        destination = config_import_destination(path)
        same_file = False
        if destination.exists():
            try:
                same_file = path.samefile(destination)
            except OSError:
                same_file = path == destination
            if not same_file:
                raise FileExistsError(destination)

        # Rename unless it's already the destination, but do fix the case
        only_case_differs = path.name != destination.name and (
            path.name.casefold() == destination.name.casefold()
        )
        if (same_file and only_case_differs) or (not same_file and path != destination):
            path.rename(destination)
        self.forget_names()
        return destination

    def write_legacy_configs(self, configs: JsonObject) -> None:
        """Write configs that very old builds kept inside the settings file."""
        for name, data in configs.items():
            path = self.path(name)
            if not path.exists():
                try:
                    write_json(path, data)
                except OSError:
                    continue

    #
    # Rules
    #

    def rules(self, name: str) -> ReplacementRules:
        return rule_list(self.load(name).get('replacement_rules', []))

    def set_rules(self, name: str, rules: ReplacementRules) -> None:
        config = self.load(name)
        config['replacement_rules'] = rules
        self.save(name, config)

    def enabled_rules(self, name: str) -> Iterator[JsonObject]:
        """The enabled rules of one config, with groups flattened."""
        for rule in iter_rules(self.rules(name)):
            if isinstance(rule, dict) and rule.get('enabled', True):
                yield rule

    def signature(self, names: Iterable[str]) -> ReplacementsSignature:
        return tuple((name, self.file_signature(self.path(name))) for name in names)

    @property
    def generation(self) -> int:
        """Bumped whenever the compiled maps may be out of date."""
        with self._lock:
            return self._generation

    def invalidate_replacements(self) -> None:
        with self._lock:
            self._compiled_signature = None
            self._compiled = None
            self._generation += 1

    def compiled(self, names: tuple[str, ...]) -> tuple[ReplacementMaps, FilteredReplacements]:
        """The proxy maps for these enabled configs, rebuilt only when a file changes."""
        signature = self.signature(names)
        if self._compiled is not None and self._compiled_signature == signature:
            return self._compiled

        rules = (rule for name in names for rule in self.enabled_rules(name))
        self._compiled = compile_rules(rules, self.folder)
        self._compiled_signature = signature
        return self._compiled
