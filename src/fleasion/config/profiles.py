"""The replacement configs: their files, which are enabled and shown, and their maps."""

from __future__ import annotations

import json
import threading
from copy import deepcopy
from operator import itemgetter
from typing import TYPE_CHECKING, Final

from .json_files import clear_read_only, config_data, load_json_file, write_json
from .replacements import (
    compile_rules,
    iter_rules,
    portable_local_path,
    resolve_local_path,
    rule_list,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from fleasion.utils.formats.json_types import JsonObject

    from .replacements import FilteredReplacements
    from .settings import Settings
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


def write_legacy_configs(folder: Path, configs: JsonObject) -> JsonObject:
    """Write configs that very old builds kept inside the settings file.

    Returns
    -------
    JsonObject
        The configs that couldn't be written, to keep for another try.
    """
    unwritten: JsonObject = {}
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return dict(configs)
    for name, data in configs.items():
        path = folder / f'{name}.json'
        if not path.exists():
            try:
                write_json(path, data)
            except OSError:
                unwritten[name] = data
    return unwritten


class ConfigProfiles:
    """The replacement configs in one folder, and which of them are enabled and shown.

    Which configs are enabled, and which one the dashboard shows, are settings.
    Reading them never touches the folder: :meth:`reconcile` drops configs
    whose files are gone, after Fleasion deletes or renames one and whenever
    the folder watcher sees the folder change.
    """

    file_signature = staticmethod(file_signature)
    """A file's stat signature; an attribute so tests can count the files a lookup reads."""

    def __init__(self, folder: Path, settings: Settings) -> None:
        self.folder = folder
        self._settings = settings
        self._lock = threading.RLock()

        # Names, refreshed whenever the folder's signature changes
        self._names: list[str] = []
        self._names_signature: FolderSignature | None = None

        # Parsed files, each with the signature it was read at
        self._data: dict[str, tuple[FileSignature, JsonObject]] = {}

        # Compiled maps for one set of enabled configs
        self._compiled_signature: ReplacementsSignature | None = None
        self._compiled: tuple[ReplacementMaps, FilteredReplacements] | None = None
        self._generation = 0

        self.folder.mkdir(parents=True, exist_ok=True)
        self.reconcile()

    #
    # Names
    #

    def names(self) -> list[str]:
        """Every config in the folder, in name order."""
        names, signature = scan_config_files(self.folder)
        if signature != self._names_signature:
            live = set(names)
            self._data = {name: cached for name, cached in self._data.items() if name in live}
            self._names = names
            self._names_signature = signature
            self.invalidate_replacements()
        return list(self._names)

    def path(self, name: str) -> Path:
        return self.folder / f'{name}.json'

    #
    # Enabled and shown
    #

    @property
    def enabled(self) -> list[str]:
        """Enabled configs in priority order; a later one wins for the same asset."""
        return list(self._settings.enabled_configs)

    @enabled.setter
    def enabled(self, names: Iterable[str]) -> None:
        self.invalidate_replacements()
        self._settings.enabled_configs = list(names)

    def is_enabled(self, name: str) -> bool:
        return name in self._settings.enabled_configs

    def set_enabled(self, name: str, enabled: bool) -> None:
        if name not in self.names():
            self.reconcile()
            return
        configs = self.enabled
        if enabled and name not in configs:
            configs.append(name)
        elif not enabled and name in configs:
            configs.remove(name)
        self.enabled = configs

    def toggle_enabled(self, name: str) -> bool:
        """Toggle a config and return its new state."""
        enabled = name in self.names() and not self.is_enabled(name)
        self.set_enabled(name, enabled)
        return enabled

    @property
    def shown(self) -> str:
        """The config the dashboard shows."""
        return self._settings.last_config

    def show(self, name: str) -> None:
        """Show a config in the dashboard, or the first one if it doesn't exist."""
        self._settings.last_config = name
        self.reconcile()

    def reconcile(self) -> bool:
        """Drop enabled and shown configs whose files are gone; return whether anything changed.

        A folder left empty gets a fresh default config.
        """
        if not (names := self.names()):
            self._save(DEFAULT_CONFIG, {'replacement_rules': []})
            names = self.names()
        changed = False

        enabled = self._settings.enabled_configs
        if (kept := [name for name in enabled if name in names]) != enabled:
            self.enabled = kept
            changed = True

        if self._settings.last_config not in names:
            self._settings.last_config = next(iter(names), DEFAULT_CONFIG)
            changed = True
        return changed

    #
    # Creating, renaming and deleting
    #

    def create(self, name: str) -> bool:
        if name in self.names() or not is_valid_config_name(name):
            return False
        self._save(name, {'replacement_rules': []})
        return True

    def duplicate(self, name: str, new_name: str) -> bool:
        names = self.names()
        if name not in names or new_name in names or not is_valid_config_name(new_name):
            return False
        self._save(new_name, deepcopy(self._load(name)))
        return True

    def delete(self, name: str) -> bool:
        """Delete a config, unless it's the last one."""
        names = self.names()
        if name not in names or len(names) <= 1:
            return False
        try:
            self.path(name).unlink()
        except OSError:
            return False
        self._data.pop(name, None)
        self._forget_names()
        self.reconcile()
        return True

    def rename(self, old_name: str, new_name: str) -> bool:
        names = self.names()
        if old_name not in names or new_name in names or not is_valid_config_name(new_name):
            return False
        try:
            self.path(old_name).rename(self.path(new_name))
        except OSError:
            return False
        if (cached := self._data.pop(old_name, None)) is not None:
            self._data[new_name] = (self.file_signature(self.path(new_name)), cached[1])
        self._forget_names()

        # The renamed config keeps its place and stays shown if it was
        self.enabled = [new_name if name == old_name else name for name in self.enabled]
        if self._settings.last_config == old_name:
            self._settings.last_config = new_name
        return True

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
        self._forget_names()
        self.reconcile()
        return destination

    #
    # Rules
    #

    def rules(self, name: str) -> ReplacementRules:
        return rule_list(self._load(name).get('replacement_rules', []))

    def set_rules(self, name: str, rules: ReplacementRules) -> None:
        config = self._load(name)
        config['replacement_rules'] = rules
        self._save(name, config)

    def enabled_rules(self, name: str) -> Iterator[JsonObject]:
        """The enabled rules of one config, with groups flattened."""
        for rule in iter_rules(self.rules(name)):
            if isinstance(rule, dict) and rule.get('enabled', True):
                yield rule

    def iter_enabled_rules(self) -> Iterator[tuple[str, int, JsonObject]]:
        """Yield ``(config_name, enabled_order, rule)`` for the enabled configs, in order."""
        for order, name in enumerate(self.enabled):
            for rule in self.enabled_rules(name):
                yield name, order, rule

    #
    # Replacement maps
    #

    def signature(self, names: Iterable[str]) -> ReplacementsSignature:
        return tuple((name, self.file_signature(self.path(name))) for name in names)

    def enabled_signature(self) -> ReplacementsSignature:
        """Changes whenever an enabled config is toggled or edited on disk."""
        return self.signature(self.enabled)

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
        with self._lock:
            if self._compiled is not None and self._compiled_signature == signature:
                return self._compiled
            generation = self._generation

        # Compiled outside the lock: resolving local assets touches the disk
        rules = (rule for name in names for rule in self.enabled_rules(name))
        compiled = compile_rules(rules, self.folder)

        # Kept only if nothing was invalidated meanwhile, such as an asset moving
        # into the configs folder, so a stale build can't outlive the invalidation
        with self._lock:
            if self._generation == generation:
                self._compiled = compiled
                self._compiled_signature = signature
        return compiled

    #
    # Local files
    #

    def resolve_local_path(self, value: str | Path) -> Path:
        """The file a rule's local path points at, preferring the configs folder."""
        return resolve_local_path(value, self.folder)

    def portable_local_path(self, path: str | Path) -> str:
        """How to store a chosen file, portably when it's inside the configs folder."""
        return portable_local_path(path, self.folder)

    #
    # Files
    #

    def _forget_names(self) -> None:
        """Rescan the folder on the next read, after Fleasion changed it."""
        with self._lock:
            self._names_signature = None
            self.invalidate_replacements()

    def _load(self, name: str) -> JsonObject:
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

    def _save(self, name: str, data: JsonObject) -> None:
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.path(name)
            clear_read_only(path)
            write_json(path, data)
            self._data[name] = (self.file_signature(path), data)
            self._forget_names()
