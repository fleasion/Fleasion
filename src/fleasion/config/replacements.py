"""Compile replacement rules into the lookup maps the proxy serves from."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

from fleasion.utils.roblox.asset_types import AssetType

from .replacement_filters import FilteredRoute, ReplacementFilter
from .types import ReplacementMode

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from fleasion.utils.formats.json_types import JsonObject, JsonValue

    from .types import ReplacementKey, ReplacementMaps, ReplacementRules

type FilteredReplacements = dict[ReplacementKey, tuple[FilteredRoute, ...]]


#
# Keys
#

_RESERVED_ASSET_TYPE_ID_MAX: Final = max(AssetType)
"""IDs up to this name asset types rather than assets."""

_VIRTUAL_ANIMATION_TYPES: Final = {
    'r6animation': 'R6Animation',
    'r15animation': 'R15Animation',
    'nonplayeranimation': 'NonPlayerAnimation',
    'r6 animation': 'R6Animation',
    'r15 animation': 'R15Animation',
    'non-player animation': 'NonPlayerAnimation',
}
"""Spellings of the animation groups that have no asset type of their own."""

VIRTUAL_ANIMATION_KEYS: Final = frozenset(_VIRTUAL_ANIMATION_TYPES.values())
"""Replacement keys for whole animation groups."""


def rule_list(value: JsonValue) -> ReplacementRules:
    """A stored rule list, or an empty one for any other shape."""
    return value if isinstance(value, list) else []


def _whole_number(text: str) -> int | None:
    """``text`` as a number, or ``None`` if it isn't one ``int`` accepts."""
    try:
        return int(text) if text.isdecimal() else None
    except ValueError:
        # More digits than Python converts
        return None


def _asset_id(value: object) -> int | None:
    """An actual integer ID, without truncating JSON floats."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return _whole_number(value.strip()) if isinstance(value, str) else None


def _qualified_key(value: str) -> str | None:
    """A ``type:id`` key for a custom asset type or a texture pack, if valid."""
    prefix, suffix = value.split(':', 1)
    if not suffix.isdecimal():
        return None
    if (type_id := _whole_number(prefix)) is not None:
        return value if type_id > _RESERVED_ASSET_TYPE_ID_MAX else None
    return value if prefix == 'TexturePack' else None


def replacement_keys(values: ReplacementRules) -> list[ReplacementKey]:
    """The asset IDs, type IDs and group keys a rule's ``replace_ids`` name."""
    keys: list[ReplacementKey] = []
    for value in values:
        if isinstance(value, str) and ':' in value:
            if qualified := _qualified_key(value):
                keys.append(qualified)
            continue

        if (asset_id := _asset_id(value)) is not None:
            if not 1 <= asset_id <= _RESERVED_ASSET_TYPE_ID_MAX:
                keys.append(asset_id)
            continue

        if isinstance(value, str):
            lowered = value.lower()
            if lowered in _VIRTUAL_ANIMATION_TYPES:
                keys.append(_VIRTUAL_ANIMATION_TYPES[lowered])
            elif (asset_type := AssetType.from_name(lowered)) is not None:
                keys.append(int(asset_type))
    return keys


#
# Portable local paths
#

MAX_CONFIG_ASSET_FOLDER_DEPTH: Final = 10
"""Deepest folder nesting a portable ``/Folder/file`` path may use."""


def _portable_parts(parts: tuple[str, ...]) -> bool:
    """Whether path parts name a file one to ten folders deep, with no tricks."""
    folders = len(parts) - 1
    return 1 <= folders <= MAX_CONFIG_ASSET_FOLDER_DEPTH and not any(
        part in {'', '.', '..'} for part in parts
    )


def resolve_local_path(value: str | Path, configs_folder: Path) -> Path:
    """Resolve a portable ``/Folder/file`` replacement path.

    A matching file below the configs folder takes priority. If it is absent,
    an existing absolute path keeps its historical meaning. Otherwise the
    configs candidate is returned, so missing-file messages point at the
    portable layout the user asked for.
    """
    text = str(value).strip()
    if not text.startswith('/') or text.startswith('//') or '\\' in text:
        return Path(text)
    parts = tuple(text[1:].split('/'))
    if not _portable_parts(parts):
        return Path(text)

    candidate = configs_folder.joinpath(*parts)
    if candidate.is_file():
        return candidate
    if (absolute := Path(text)).is_file():
        return absolute
    return candidate


def portable_local_path(path: str | Path, configs_folder: Path) -> str:
    """Store a file inside the configs folder as a portable ``/Folder/file`` path."""
    path = Path(path)
    try:
        relative = path.resolve().relative_to(configs_folder.resolve())
    except OSError, ValueError:
        return str(path)
    return f'/{relative.as_posix()}' if _portable_parts(relative.parts) else str(path)


#
# Rules
#


def iter_rules(entries: ReplacementRules) -> Iterator[JsonValue]:
    """Yield rules depth-first, stepping into organizational groups."""
    for entry in entries:
        if isinstance(entry, dict) and entry.get('type') == 'group':
            yield from iter_rules(rule_list(entry.get('children', [])))
        else:
            yield entry


def _mode(rule: JsonObject) -> ReplacementMode | None:
    """A rule's mode, honouring the legacy ``remove`` flag; ``None`` if unknown."""
    if 'remove' in rule and 'mode' not in rule:
        return ReplacementMode.REMOVE if rule.get('remove') else ReplacementMode.ID
    mode = rule.get('mode', ReplacementMode.ID)
    return ReplacementMode(mode) if isinstance(mode, str) and mode in ReplacementMode else None


def _text(rule: JsonObject, key: str) -> str:
    value = rule.get(key)
    return value if isinstance(value, str) else ''


def _apply(rule: JsonObject, maps: ReplacementMaps, resolve: Callable[[str], str]) -> None:
    """Add one unfiltered rule's claims to the maps; a rule without a target removes."""
    replacements, removals, cdn, local = maps
    keys = replacement_keys(rule_list(rule.get('replace_ids', [])))

    match _mode(rule):
        case ReplacementMode.REMOVE:
            removals.update(keys)
        case ReplacementMode.CDN:
            if url := _text(rule, 'cdn_url'):
                cdn.update(dict.fromkeys(keys, url))
            else:
                removals.update(keys)
        case ReplacementMode.LOCAL:
            if path := _text(rule, 'local_path'):
                local.update(dict.fromkeys(keys, resolve(path)))
            else:
                removals.update(keys)
        case ReplacementMode.ID:
            target = rule.get('with_id')
            if target is None:
                removals.update(keys)
            elif (target_id := _asset_id(target)) is not None and not (
                0 <= target_id <= _RESERVED_ASSET_TYPE_ID_MAX
            ):
                replacements.update(dict.fromkeys(keys, target_id))
        case None:
            pass


def _filtered_route(
    rule: JsonObject, resolve: Callable[[str], str]
) -> tuple[bool, FilteredRoute | None]:
    """Whether ``rule`` is a filtered local or CDN rule, and its route if usable."""
    filters = ReplacementFilter.from_config(rule.get('filters'))
    mode = _mode(rule)
    if filters is None or mode not in {ReplacementMode.CDN, ReplacementMode.LOCAL}:
        return False, None
    if mode is ReplacementMode.CDN:
        url = _text(rule, 'cdn_url')
        return True, FilteredRoute(filters, mode, url) if url else None
    path = _text(rule, 'local_path')
    return True, FilteredRoute(filters, ReplacementMode.LOCAL, resolve(path)) if path else None


def compile_rules(
    rules: Iterable[JsonObject], configs_folder: Path
) -> tuple[ReplacementMaps, FilteredReplacements]:
    """Build the proxy's maps from enabled rules, later rules winning.

    Filtered rules are kept apart, because whether they apply depends on the
    original asset's bytes, which the proxy only sees per download.
    """

    def resolve(path: str) -> str:
        return str(resolve_local_path(path, configs_folder))

    maps: ReplacementMaps = ({}, set(), {}, {})
    filtered: dict[ReplacementKey, list[FilteredRoute]] = {}
    for rule in rules:
        is_filtered, route = _filtered_route(rule, resolve)
        if not is_filtered:
            _apply(rule, maps, resolve)
        elif route is not None:
            for key in replacement_keys(rule_list(rule.get('replace_ids', []))):
                filtered.setdefault(key, []).append(route)
    return maps, {key: tuple(routes) for key, routes in filtered.items()}


def replacement_rule_claims(rule: JsonObject) -> Iterator[tuple[ReplacementKey, ReplacementMode]]:
    """The keys a rule actually contributes to the proxy maps, with their mode."""
    maps: ReplacementMaps = ({}, set(), {}, {})
    _apply(rule, maps, str)
    replacements, removals, cdn, local = maps
    for key in replacements:
        yield key, ReplacementMode.ID
    for key in removals:
        yield key, ReplacementMode.REMOVE
    for key in cdn:
        yield key, ReplacementMode.CDN
    for key in local:
        yield key, ReplacementMode.LOCAL
