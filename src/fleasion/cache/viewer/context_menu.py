"""The cache table's context menu: what can be done with the selected assets."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from libfleasion.animation import Rig
from PySide6.QtWidgets import QMenu

from fleasion.cache.export_formats import ExportFormat, in_menu_order
from fleasion.localization import tr

from .columns import Column

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

    from PySide6.QtWidgets import QWidget

    from fleasion.cache.cache_manager import CacheManager

    from .records import AssetRecord

MODIFIED_FORMATS = frozenset({ExportFormat.MODIFIED_RBXM, ExportFormat.MODIFIED_RBXMX})
"""The formats that write a document as edited in the structure viewer."""

_FALLBACK_FORMATS = frozenset({ExportFormat.BIN, ExportFormat.RAW})
"""The formats every asset can be exported in."""


class CreatorField(Enum):
    """What of an asset's creator to copy."""

    NAME = 'name'
    """The creator's display name."""

    ID = 'id'
    """The creator's user or group ID."""


@dataclass(frozen=True, slots=True)
class MenuHandlers:
    """What each entry of the menu does, given by the tab that owns the selection."""

    replace: Callable[[], None]
    replace_with: Callable[[], None]
    export: Callable[[ExportFormat], None]
    copy_column: Callable[[Column], None]
    copy_creator: Callable[[CreatorField], None]
    copy_converted: Callable[[], None]
    open_creator: Callable[[], None]
    export_game_dump: Callable[[], None]
    convert_rig: Callable[[Rig], None]
    delete: Callable[[], None]


def export_formats(
    cache_manager: CacheManager, assets: Sequence[AssetRecord], *, edited: bool
) -> frozenset[ExportFormat]:
    """The formats every selected asset can be exported in.

    An edited document, when it is the only one selected, can also be
    exported as edited.
    """
    formats: set[ExportFormat] | None = None
    for asset in assets:
        available = set(
            cache_manager.get_available_export_formats_for_asset(asset['id'], asset['type'])
        )
        formats = available if formats is None else formats & available
    if not formats:
        return _FALLBACK_FORMATS
    if edited and len(assets) == 1 and ExportFormat.DOCUMENT_RBXM in formats:
        formats |= MODIFIED_FORMATS
    return frozenset(formats)


def other_rig(rig: Rig) -> Rig:
    """The rig to retarget an animation of a rig to: R6 for R15, otherwise R15."""
    return Rig.R6 if rig is Rig.R15 else Rig.R15


def asset_menu(
    parent: QWidget,
    *,
    formats: Collection[ExportFormat],
    proxy_enabled: bool,
    retarget: Rig | None,
    handlers: MenuHandlers,
) -> QMenu:
    """The menu for the selected assets.

    Parameters
    ----------
    parent
        The widget the menu belongs to.
    formats
        The formats the selection can be exported in.
    proxy_enabled
        Whether the replacer, which the proxy runs, can take the selection.
    retarget
        The rig a lone selected animation can be converted to, or None.
    handlers
        What each entry does.
    """
    menu = QMenu(parent)
    replace = menu.addAction(tr('ui.cache.cache_viewer.replace'))
    replace.setEnabled(proxy_enabled)
    replace.triggered.connect(handlers.replace)
    replace_with = menu.addAction(tr('ui.cache.cache_viewer.replace_with'))
    replace_with.setEnabled(proxy_enabled)
    replace_with.triggered.connect(handlers.replace_with)

    export_menu = menu.addMenu(tr('cache.context.export_selected'))
    for export_format in in_menu_order(set(formats)):
        action = export_menu.addAction(export_format.label)
        action.triggered.connect(lambda _=False, chosen=export_format: handlers.export(chosen))
    menu.addSeparator()

    # Copying a column, the creator, or the asset converted to a file
    copy_menu = menu.addMenu(tr('cache.context.copy'))
    for label, column in (
        (tr('ui.cache.cache_viewer.hash_name'), Column.HASH_NAME),
        (tr('ui.cache.cache_viewer.asset_id'), Column.ASSET_ID),
        (tr('ui.cache.cache_viewer.url'), Column.URL),
    ):
        action = copy_menu.addAction(label)
        action.triggered.connect(lambda _=False, chosen=column: handlers.copy_column(chosen))
    copy_menu.addSeparator()
    for label, field in (
        (tr('ui.cache.cache_viewer.creator_name'), CreatorField.NAME),
        (tr('ui.cache.cache_viewer.creator_id'), CreatorField.ID),
    ):
        action = copy_menu.addAction(label)
        action.triggered.connect(lambda _=False, chosen=field: handlers.copy_creator(chosen))
    if any(export_format.is_conversion for export_format in formats):
        copy_menu.addSeparator()
        copy_menu.addAction(tr('ui.cache.cache_viewer.converted_data')).triggered.connect(
            handlers.copy_converted
        )

    menu.addAction(tr('ui.cache.cache_viewer.open_creator')).triggered.connect(
        handlers.open_creator
    )
    menu.addAction(tr('ui.cache.cache_viewer.export_as_game_dump')).triggered.connect(
        handlers.export_game_dump
    )
    if retarget is not None:
        rig_label = tr('cache.rig.r6') if retarget is Rig.R6 else tr('cache.rig.r15')
        convert = menu.addAction(tr('ui.cache.cache_viewer.convert_to_value', value0=rig_label))
        convert.triggered.connect(lambda: handlers.convert_rig(retarget))

    menu.addSeparator()
    menu.addAction(tr('ui.cache.cache_viewer.delete_selected')).triggered.connect(handlers.delete)
    return menu
