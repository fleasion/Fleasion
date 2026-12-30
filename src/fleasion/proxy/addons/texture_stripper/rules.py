"""The replacement rules one batch request is rewritten with.

Rules are keyed, from most to least specific, by TexturePack slot
(``pack:index``), asset ID, wildcard slot (``TexturePack:index``) and asset
type. A batch first adjusts the configured maps: dummy IDs are dropped,
private targets become local files, sub-asset IDs become slot keys and
removed TexturePack slots become a blank placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fleasion.proxy.assets.texpack_slots import normalize_asset_id
from fleasion.utils import format_count, log_buffer

from .textures import WILDCARD_PACK

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from fleasion.config.types import ReplacementMaps
    from fleasion.proxy.assets.texpack_slots import AssetKey

    from .precheck import ReplacementPrecheck
    from .routes import FilteredRoutes

# Replacement IDs that mean "no replacement" in the config UI
_DUMMY_IDS = frozenset({0, 1})


def _is_slot_key(key: AssetKey) -> bool:
    """Whether a key names a TexturePack slot, for one pack or every pack."""
    if not isinstance(key, str) or ':' not in key:
        return False
    pack, index = key.split(':', 1)
    return index.isdigit() and (pack.isdigit() or pack == WILDCARD_PACK)


@dataclass(slots=True)
class BatchRules:
    """Replacement maps adjusted for one batch request."""

    replacements: dict[AssetKey, int]
    removals: set[AssetKey]
    cdn: dict[AssetKey, str]
    local: dict[AssetKey, str]
    filtered: Mapping[AssetKey, FilteredRoutes]

    # Local rules that only stand in for a removed TexturePack slot
    blank_slots: set[AssetKey] = field(default_factory=set[int | str])

    @classmethod
    def from_maps(
        cls, maps: ReplacementMaps, filtered: Mapping[AssetKey, FilteredRoutes]
    ) -> BatchRules:
        replacements, removals, cdn, local = maps
        return cls(
            replacements={
                key: value
                for key, value in replacements.items()
                if normalize_asset_id(value) not in _DUMMY_IDS
            },
            removals=set(removals),
            cdn=dict(cdn),
            local=dict(local),
            filtered=filtered,
        )

    #
    # Adjustments
    #

    def use_predownloaded(self, precheck: ReplacementPrecheck) -> None:
        """Serve private replacement targets from their local copies.

        They then follow the same path as configured local files: the batch
        body stays unmodified and the CDN URL is mapped at response time. A
        TexturePack download is an XML manifest, not map content, so it keeps
        the parent ID swap instead.
        """
        for original_id, replacement_id in list(self.replacements.items()):
            local = precheck.local_replacement(replacement_id)
            if local is not None:
                del self.replacements[original_id]
                self.local[original_id] = local

    def resolve_subassets(self, lookup: Mapping[int, tuple[tuple[int, int], ...]]) -> None:
        """Rewrite rules for a TexturePack sub-asset ID to its ``pack:index`` keys.

        A rule may target a map's own asset ID, such as a pack's Normal map,
        which never appears in a batch. The cache scraper records which packs
        and slots each sub-asset belongs to.
        """
        for sub_id in self.all_keys():
            if not isinstance(sub_id, int) or sub_id not in lookup:
                continue
            slot_keys = [f'{parent_id}:{index}' for parent_id, index in lookup[sub_id]]
            if sub_id in self.replacements:
                self.replacements.update(dict.fromkeys(slot_keys, self.replacements.pop(sub_id)))
            if sub_id in self.cdn:
                self.cdn.update(dict.fromkeys(slot_keys, self.cdn.pop(sub_id)))
            if sub_id in self.local:
                self.local.update(dict.fromkeys(slot_keys, self.local.pop(sub_id)))
            if sub_id in self.removals:
                self.removals.discard(sub_id)
                self.removals.update(slot_keys)

    def blank_removed_slots(self, blank_path: Callable[[], str | None]) -> None:
        """Serve removed TexturePack slots a blank map instead of dropping them.

        Dropping a slot from the batch breaks the whole pack in Roblox. An
        explicit replacement for the slot wins over a removal inherited from
        another enabled config.
        """
        slot_removals = {key for key in self.removals if _is_slot_key(key)}
        blank = blank_path() if slot_removals else None
        if blank is None:
            return
        self.removals -= slot_removals
        for key in slot_removals:
            if key not in self.local:
                self.local[key] = blank
                self.blank_slots.add(key)
        log_buffer.log(
            'TexPack',
            f'Routing {format_count(slot_removals, "slot removal")} to blank placeholder',
        )

    #
    # Queries
    #

    def all_keys(self) -> set[AssetKey]:
        return {*self.replacements, *self.cdn, *self.local, *self.removals}

    def has_slot_rules(self) -> bool:
        return any(isinstance(key, str) and ':' in key for key in self.all_keys())

    def slot_target_ids(self) -> set[int]:
        """Pack IDs that slot rules name, so their entries are mapped to slots."""
        ids: set[int] = set()
        for key in self.all_keys():
            if isinstance(key, str) and ':' in key:
                pack = key.split(':', 1)[0]
                if pack.isdigit():
                    ids.add(int(pack))
        return ids

    def has_replacement(self, keys: Iterable[AssetKey]) -> bool:
        """Whether any key has a real replacement, not just a blank slot."""
        return any(
            key in self.replacements
            or key in self.cdn
            or (key in self.local and key not in self.blank_slots)
            for key in keys
        )

    def winning_keys(self, key_groups: Iterable[list[AssetKey]]) -> list[AssetKey]:
        """Return the most specific key group that any rule matches.

        Specificity is resolved across all replacement modes first. Otherwise
        a broad type rule could rewrite an asset to a shared ID, and an exact
        local or CDN rule would then attach to every asset that type rule
        rewrote.
        """
        for keys in key_groups:
            if any(
                key in self.replacements or key in self.cdn or key in self.local for key in keys
            ):
                return keys
        return []

    def should_remove(
        self,
        asset_id: AssetKey | None,
        map_index: int | None,
        type_keys: Iterable[AssetKey],
    ) -> bool:
        """Whether a removal rule drops this entry, by slot, ID or type."""
        if not self.removals:
            return False
        if (
            map_index is not None
            and asset_id is not None
            and (
                f'{asset_id}:{map_index}' in self.removals
                or f'{WILDCARD_PACK}:{map_index}' in self.removals
            )
        ):
            return True
        return asset_id in self.removals or any(key in self.removals for key in type_keys)
