"""Rewrite one asset batch request for the enabled replacement rules.

Removal rules drop entries, ID rules swap the requested asset ID, and local
or CDN rules queue a route that the batch response later ties to a CDN URL.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fleasion.config.replacement_filters import ALWAYS, FilteredRoute
from fleasion.config.types import ReplacementMode
from fleasion.proxy.assets.texpack_slots import (
    AssetKey,
    decode_slot,
    normalize_asset_id,
    request_slot_map,
)
from fleasion.utils import log_buffer
from fleasion.utils.animation.rig import VIRTUAL_ANIMATION_RIGS

from . import entries, textures
from .routes import ANY_RIG, AnimCandidate, RouteAction, SentBatch

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from fleasion.utils.formats.json_types import JsonArray, JsonObject, JsonValue

    from .routes import AnimRoute, FilteredRoutes, RemovedRequest
    from .rules import BatchRules
    from .stripper import TextureStripper
    from .textures import NormalOverrides, OrmOverrides


@dataclass(slots=True)
class _Entry:
    """A batch entry and what rule matching learned about it.

    ``asset_id`` is the originally requested ID, kept after an ID rule swaps it.
    """

    item: JsonObject
    asset_id: AssetKey | None
    map_index: int | None
    type_keys: list[AssetKey]
    is_animation: bool

    @property
    def slot_key(self) -> str | None:
        asset_id = self.asset_id
        if asset_id is None or self.map_index is None:
            return None
        return f'{asset_id}:{self.map_index}'

    @property
    def wildcard_key(self) -> str | None:
        if self.map_index is None:
            return None
        return f'{textures.WILDCARD_PACK}:{self.map_index}'

    def key_groups(self) -> tuple[list[AssetKey], ...]:
        """Rule keys from most to least specific: slot, ID, wildcard slot, type."""
        asset_id = self.asset_id
        return (
            [self.slot_key] if self.slot_key is not None else [],
            [asset_id] if asset_id is not None else [],
            [self.wildcard_key] if self.wildcard_key is not None else [],
            self.type_keys,
        )


def filtered_candidates(
    key_groups: tuple[list[AssetKey], ...],
    winning_keys: list[AssetKey],
    filtered_routes: Mapping[AssetKey, FilteredRoutes],
    unconditional_local: str | None,
    unconditional_cdn: str | None,
) -> FilteredRoutes:
    """Filtered routes for one asset, ending with its unfiltered fallback.

    Specificity works as for unfiltered rules: a filtered type rule never
    overrides an unfiltered rule for the asset's own ID. At equal
    specificity the filtered rules are tried first, and the unfiltered
    local/CDN rule serves whatever they do not match. ID rules at that
    level are not applied, since the request must keep the original ID.
    """
    filtered_level = next(
        (i for i, keys in enumerate(key_groups) if any(k in filtered_routes for k in keys)),
        None,
    )
    if filtered_level is None:
        return ()
    winning_level = next(
        (i for i, keys in enumerate(key_groups) if keys is winning_keys and keys),
        len(key_groups),
    )
    if winning_level < filtered_level:
        return ()
    candidates = [
        route for key in key_groups[filtered_level] for route in filtered_routes.get(key, ())
    ]
    if winning_level == filtered_level:
        if unconditional_local is not None:
            candidates.append(FilteredRoute(ALWAYS, ReplacementMode.LOCAL, unconditional_local))
        elif unconditional_cdn is not None:
            candidates.append(FilteredRoute(ALWAYS, ReplacementMode.CDN, unconditional_cdn))
    return tuple(candidates)


@dataclass(slots=True)
class BatchRequest:
    """One batch request being rewritten.

    Parameters
    ----------
    stripper
        Supplies the route table, router and replacement collaborators.
    batch_id
        Prefix of every route key queued for this batch.
    items
        The decoded request, modified in place.
    rules
        The adjusted rules for this batch.
    """

    stripper: TextureStripper
    batch_id: str
    items: JsonArray
    rules: BatchRules
    modified: bool = False
    _entries: list[_Entry] = field(default_factory=list[_Entry])
    _original_ids: dict[int, JsonValue] = field(default_factory=dict[int, 'JsonValue'])
    _orm: OrmOverrides = field(default_factory=dict[AssetKey, textures.ChannelPaths])
    _normal: NormalOverrides = field(default_factory=dict[AssetKey, 'str | int | None'])
    _animation_rules: dict[AssetKey, AnimRoute] = field(default_factory=dict[AssetKey, 'AnimRoute'])

    def rewrite(self) -> tuple[JsonArray, JsonArray] | None:
        """Apply the rules, returning the new request and its scraper copy.

        The scraper copy has the original asset IDs restored, index-aligned
        with the upstream response, so the cache stores content under them.
        ``None`` means the request needs no change.
        """
        any_replacement = self._drop_removed()

        # Slot rules can affect an ORM request even when its own slot did not match
        if (
            not self.modified
            and not any_replacement
            and not self.rules.filtered
            and not self.rules.has_slot_rules()
        ):
            return None

        self._orm, self._normal = textures.channel_overrides(
            self.rules.replacements, self.rules.cdn, self.rules.local
        )
        for index, entry in enumerate(self._entries):
            self._route(index, entry)
        slots = {
            index: entry.map_index
            for index, entry in enumerate(self._entries)
            if entry.map_index is not None
        }
        if slots or self._original_ids:
            self.stripper.routes.record_sent(self.batch_id, SentBatch(slots, self._original_ids))
        if not self.modified:
            return None

        # Restore original IDs only in the copy handed to the cache scraper
        if not self._original_ids:
            return self.items, self.items
        scraper_items: JsonArray = [
            {**item, 'assetId': self._original_ids[index]}
            if index in self._original_ids and isinstance(item, dict)
            else item
            for index, item in enumerate(self.items)
        ]
        return self.items, scraper_items

    def route_slot(self, asset_id: AssetKey, slot: int, type_id: AssetKey | None) -> str:
        """Queue the route of one TexturePack slot, returning the key it is queued under.

        This is for a slot that is no longer, or not fully, named by a batch
        entry. Nothing is queued when no rule covers it.
        """
        item: JsonObject = {
            'assetId': asset_id,
            'assetType': 'TexturePack',
            'requestId': 'slot',
        }
        if type_id is not None:
            item['assetTypeId'] = type_id
        self._orm, self._normal = textures.channel_overrides(
            self.rules.replacements, self.rules.cdn, self.rules.local
        )
        self._route(0, _Entry(item, asset_id, slot, entries.type_keys(item), is_animation=False))
        return f'{self.batch_id}_slot'

    #
    # Removals
    #

    def _drop_removed(self) -> bool:
        """Drop removed entries and record them, returning whether any rule matched.

        Any replacement for an entry beats its removal.
        """
        slots = request_slot_map(self.items, self.rules.slot_target_ids())
        kept: JsonArray = []
        removed_ids: list[AssetKey] = []
        removed_requests: list[RemovedRequest] = []
        any_replacement = False
        for index, item in enumerate(self.items):
            if not isinstance(item, dict):
                continue
            entry = _Entry(
                item,
                normalize_asset_id(item.get('assetId')),
                slots.get(index),
                entries.type_keys(item),
                entries.is_animation(item),
            )
            keys = [key for group in entry.key_groups() for key in group]
            has_replacement = self.rules.has_replacement(keys)

            # A rule for one rig can only be judged once the original was downloaded,
            # which removing this very asset makes pointless
            if not has_replacement and entry.asset_id not in self.rules.removals:
                has_replacement = self._has_rig_rule(entry)
            any_replacement |= has_replacement

            # Removal falls back to the entry's own fidelity for its slot
            removal_slot = entry.map_index if entry.map_index is not None else decode_slot(item)
            if not has_replacement and self.rules.should_remove(
                entry.asset_id, removal_slot, entry.type_keys
            ):
                removed_ids.append(entry.asset_id if entry.asset_id is not None else '?')
                request_id = item.get('requestId')
                if isinstance(request_id, str | int) and not isinstance(request_id, bool):
                    removed_requests.append((request_id, item.get('assetId')))
                continue
            kept.append(item)
            self._entries.append(entry)

        if len(kept) < len(self.items):
            self.stripper.removal_log.log(removed_ids)
            if removed_requests and self.batch_id:
                self.stripper.routes.record_removed(self.batch_id, removed_requests)
            self.items = kept
            self.modified = True
        return any_replacement

    #
    # Routing
    #

    def _route(self, index: int, entry: _Entry) -> None:
        """Apply the winning rule for one entry."""
        rules = self.rules
        asset_id = entry.asset_id
        request_id = entry.item.get('requestId')
        request_key = f'{self.batch_id}_{request_id}'
        is_solidmodel = entries.is_solidmodel(entry.item)

        # The most specific key group wins across every replacement mode
        groups = entry.key_groups()
        winning = rules.winning_keys(groups)
        winning_local = next((key for key in winning if key in rules.local), None)
        winning_cdn = next((key for key in winning if key in rules.cdn), None)

        # Only a rule for the asset itself is more specific than one for its rig
        if (
            winning is not groups[1]
            and asset_id not in rules.filtered
            and self._has_rig_rule(entry)
        ):
            self._route_rigs(request_key, entry)
            return

        # Filtered rules decide from the original's bytes, so the ID must stay
        if (
            rules.filtered
            and request_id
            and asset_id
            and entry.map_index is None
            and not is_solidmodel
        ):
            candidates = filtered_candidates(
                groups,
                winning,
                rules.filtered,
                rules.local.get(winning_local) if winning_local is not None else None,
                rules.cdn.get(winning_cdn) if winning_cdn is not None else None,
            )
            if candidates:
                self.stripper.routes.queue_filtered(request_key, candidates)
                return

        # An ID rule applies only when no local or CDN rule is as specific
        matched = None
        if winning_local is None and winning_cdn is None:
            matched = next((key for key in winning if key in rules.replacements), None)
        if matched is not None and self._swap_id(
            index, entry, matched, is_solidmodel=is_solidmodel
        ):
            return
        if not request_id or not asset_id:
            return

        # Per-channel ORM rules composite into the ORM slot before plain routing
        if (
            entry.map_index == 2
            and self._orm
            and self._route_orm(
                request_key,
                asset_id,
                own_rules_only=winning is groups[1],
                is_solidmodel=is_solidmodel,
            )
        ):
            return
        self._route_file(
            request_key,
            entry,
            winning,
            winning_cdn,
            winning_local,
            matched=matched,
            is_solidmodel=is_solidmodel,
        )

    def _swap_id(
        self, index: int, entry: _Entry, matched: AssetKey, *, is_solidmodel: bool
    ) -> bool:
        """Apply an ID rule, returning True when the entry needs nothing more.

        Only a slot rule stands for a single image that is downloaded and
        converted to KTX2. A whole-pack ID or type rule keeps the parent ID
        swap so Roblox resolves every map from the replacement pack; treating
        the pack as an image would serve its XML for every slot.
        """
        item = entry.item
        asset_id = entry.asset_id
        request_id = item.get('requestId')
        replacement_id = self.rules.replacements[matched]
        if (
            matched in {entry.slot_key, entry.wildcard_key}
            and request_id
            and asset_id
            and str(replacement_id).isdigit()
            and self.stripper.route_slot_replacement(
                f'{self.batch_id}_{request_id}',
                asset_id,
                int(replacement_id),
                source_key=matched,
                map_index=entry.map_index,
                is_solidmodel=is_solidmodel,
            )
        ):
            self.modified = True
            return True

        self._original_ids[index] = item.get('assetId')
        item['assetId'] = replacement_id
        slot_info = f' (slot {entry.map_index})' if matched == entry.slot_key else ''
        log_buffer.log('Replacer', f'Replaced {asset_id} -> {replacement_id}{slot_info}')
        self.modified = True
        return False

    def _has_rig_rule(self, entry: _Entry) -> bool:
        """Whether a usable rule for animations of one rig may cover an entry."""
        return bool(
            entry.is_animation
            and entry.asset_id
            and entry.item.get('requestId')
            and self._animation_candidates(VIRTUAL_ANIMATION_RIGS)
        )

    def _route_rigs(self, request_key: str, entry: _Entry) -> None:
        """Queue the rules for animations of one rig.

        Which one applies is only known from the original, so all of them are
        queued to pick from. Rules for every animation take what is left.
        """
        candidates = self._animation_candidates((*VIRTUAL_ANIMATION_RIGS, *entry.type_keys))
        routes = self.stripper.routes
        routes.queue(request_key, (RouteAction.LOCAL, candidates[0].path or ''))
        routes.queue_anim(request_key, candidates)
        self.modified = True

    def _animation_candidates(self, keys: Iterable[AssetKey]) -> AnimRoute:
        """What the rules for some rigs or types do, in the order to try them.

        Each key is resolved once per batch, as that may take a download.
        """
        candidates: list[AnimCandidate] = []
        for key in dict.fromkeys(keys):
            if key not in self._animation_rules:
                self._animation_rules[key] = tuple(self._resolve_animation_rules(key))
            candidates += self._animation_rules[key]
        return tuple(candidates)

    def _resolve_animation_rules(self, key: AssetKey) -> Iterator[AnimCandidate]:
        """Yield a key's filtered rules, then the one for what they do not match."""
        rules = self.rules
        rig = VIRTUAL_ANIMATION_RIGS.get(key) if isinstance(key, str) else None
        rigs = ANY_RIG if rig is None else frozenset({rig})

        for route in rules.filtered.get(key, ()):
            path: str | None = route.value
            if route.mode is ReplacementMode.CDN:
                path = self.stripper.router.download(route.value, 'animation')
            if path is not None:
                yield AnimCandidate(path, rigs, route.filters)

        # A replacement beats a removal even while its file is unavailable
        if rules.has_replacement([key]):
            path = self._animation_file(key)
            if path is not None:
                yield AnimCandidate(path, rigs)
        elif key in rules.removals:
            yield AnimCandidate(None, rigs)

    def _animation_file(self, key: AssetKey) -> str | None:
        """The local file a rule replaces animations with, downloading its target if needed."""
        rules = self.rules
        if key in rules.local:
            return rules.local[key]
        if key in rules.cdn:
            return self.stripper.router.download(rules.cdn[key], 'animation')
        return self.stripper.precheck.local_copy(int(rules.replacements[key]))

    def _route_orm(
        self,
        request_key: str,
        asset_id: AssetKey,
        *,
        own_rules_only: bool,
        is_solidmodel: bool,
    ) -> bool:
        """Serve a composite of the pack's ORM channel rules, if one can be built.

        A rule for the whole asset leaves only the pack's own channel rules. A
        failed composite falls through to plain routing as a best effort.
        """
        orm = self._orm
        if own_rules_only:
            orm = {asset_id: orm[asset_id]} if asset_id in orm else {}
        channels, normal_source = textures.channels_for_pack(asset_id, orm, self._normal)
        if not channels:
            return False
        composite = self.stripper.orm.build(asset_id, channels, normal_source=normal_source)
        if not composite:
            return False
        self.stripper.router.route_local(
            request_key,
            asset_id,
            composite,
            is_solidmodel=is_solidmodel,
            is_texpack=True,
            source_key=f'ORM[{", ".join(sorted(map(str, channels)))}]',
            map_index=2,
        )
        self.modified = True
        return True

    def _route_file(
        self,
        request_key: str,
        entry: _Entry,
        winning: list[AssetKey],
        cdn_key: AssetKey | None,
        winning_local: AssetKey | None,
        *,
        matched: AssetKey | None,
        is_solidmodel: bool,
    ) -> None:
        """Queue the winning local or CDN rule, preferring explicit local content.

        A blank slot synthesized from a removal rule is only a fallback when
        no replacement of any kind matched the entry.
        """
        rules = self.rules
        local_key = winning_local if winning_local not in rules.blank_slots else None
        if local_key is None and matched is None and cdn_key is None:
            local_key = next(
                (k for k in winning if k in rules.local and k in rules.blank_slots), None
            )

        is_texpack = entries.is_texturepack(entry.item)
        if local_key is not None:
            local_path = rules.local[local_key]
            self.stripper.router.route_local(
                request_key,
                entry.asset_id,
                local_path,
                is_solidmodel=is_solidmodel,
                is_texpack=is_texpack or ':' in str(local_key),
                source_key=local_key,
                map_index=entry.map_index,
            )
            if entry.is_animation:
                self.stripper.routes.queue_anim(request_key, (AnimCandidate(local_path),))
        elif cdn_key is not None:
            self.stripper.router.route_cdn(
                request_key,
                entry.asset_id,
                rules.cdn[cdn_key],
                is_solidmodel=is_solidmodel,
                is_texpack=is_texpack or ':' in str(cdn_key),
                map_index=entry.map_index,
            )
