"""Asset types as the cache viewer names and groups them: type filters, categories and labels."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from fleasion.cache.asset_content import AssetContent
from fleasion.cache.cache_manager import entry_content
from fleasion.localization import tr
from fleasion.utils.roblox.asset_types import AssetType

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

type TypeFilter = int | str
"""An asset type ID, or the name of a virtual type such as ``R6Animation`` or ``Json``."""

JSON_FILTER: Final = AssetContent.JSON.type_name or ''
"""The filter for assets whose payload is JSON."""


CATEGORY_TYPES: Final[Mapping[str, Sequence[TypeFilter]]] = {
    'models_3d': [
        AssetType.Mesh,
        AssetType.Model,
        AssetType.SolidModel,
        AssetType.MeshPart,
        AssetType.Package,
        AssetType.Head,
        AssetType.DynamicHead,
        AssetType.MeshHiddenSurfaceRemoval,
    ],
    'images_textures': [
        AssetType.Image,
        AssetType.Decal,
        AssetType.TexturePack,
        AssetType.Badge,
        AssetType.GroupEmblem,
        AssetType.Face,
    ],
    'audio_video': [AssetType.Audio, AssetType.Video, AssetType.YouTubeVideo],
    'animations': [
        AssetType.Animation,
        'R6Animation',
        'R15Animation',
        'NonPlayerAnimation',
        AssetType.ClimbAnimation,
        AssetType.DeathAnimation,
        AssetType.FallAnimation,
        AssetType.IdleAnimation,
        AssetType.JumpAnimation,
        AssetType.RunAnimation,
        AssetType.SwimAnimation,
        AssetType.WalkAnimation,
        AssetType.PoseAnimation,
        AssetType.EmoteAnimation,
        AssetType.MoodAnimation,
    ],
    'avatar_parts': [
        AssetType.Avatar,
        AssetType.Arms,
        AssetType.Legs,
        AssetType.Torso,
        AssetType.RightArm,
        AssetType.LeftArm,
        AssetType.LeftLeg,
        AssetType.RightLeg,
    ],
    'clothing': [AssetType.TShirt, AssetType.Shirt, AssetType.Pants, AssetType.Hat, AssetType.Gear],
    'accessories': [
        AssetType.HairAccessory,
        AssetType.FaceAccessory,
        AssetType.NeckAccessory,
        AssetType.ShoulderAccessory,
        AssetType.FrontAccessory,
        AssetType.BackAccessory,
        AssetType.WaistAccessory,
        AssetType.EarAccessory,
        AssetType.EyeAccessory,
        AssetType.TShirtAccessory,
        AssetType.ShirtAccessory,
        AssetType.PantsAccessory,
        AssetType.JacketAccessory,
        AssetType.SweaterAccessory,
        AssetType.ShortsAccessory,
        AssetType.LeftShoeAccessory,
        AssetType.RightShoeAccessory,
        AssetType.DressSkirtAccessory,
        AssetType.EyebrowAccessory,
        AssetType.EyelashAccessory,
    ],
    'scripts_data': [
        AssetType.Lua,
        AssetType.HTML,
        AssetType.Text,
        AssetType.Code,
        AssetType.Plugin,
        AssetType.CodeSnippet,
        AssetType.LocalizationTableManifest,
        AssetType.LocalizationTableTranslation,
        AssetType.FontFace,
        AssetType.FontFamily,
        AssetType.App,
        AssetType.GamePass,
        AssetType.Place,
        JSON_FILTER,
    ],
}
"""The types each category of the type filter groups, by category."""


_CATEGORY_NAMES: Final[Mapping[str, str]] = {
    'models_3d': 'asset_filter.category.models_3d',
    'images_textures': 'asset_filter.category.images_textures',
    'audio_video': 'asset_filter.category.audio_video',
    'animations': 'asset_filter.category.animations',
    'avatar_parts': 'asset_filter.category.avatar_parts',
    'clothing': 'asset_filter.category.clothing',
    'accessories': 'asset_filter.category.accessories',
    'scripts_data': 'asset_filter.category.scripts_data',
}
"""The translation identifier of each category's name."""

_TYPE_NAMES: Final[Mapping[TypeFilter, str]] = {
    'R6Animation': 'asset_filter.type.r6_animation',
    'R15Animation': 'asset_filter.type.r15_animation',
    'NonPlayerAnimation': 'asset_filter.type.non_player_animation',
    JSON_FILTER: 'asset_filter.type.json',
    AssetType.Image: 'asset_filter.type.1',
    AssetType.TShirt: 'asset_filter.type.2',
    AssetType.Audio: 'asset_filter.type.3',
    AssetType.Mesh: 'asset_filter.type.4',
    AssetType.Lua: 'asset_filter.type.5',
    AssetType.HTML: 'asset_filter.type.6',
    AssetType.Text: 'asset_filter.type.7',
    AssetType.Hat: 'asset_filter.type.8',
    AssetType.Place: 'asset_filter.type.9',
    AssetType.Model: 'asset_filter.type.10',
    AssetType.Shirt: 'asset_filter.type.11',
    AssetType.Pants: 'asset_filter.type.12',
    AssetType.Decal: 'asset_filter.type.13',
    AssetType.Avatar: 'asset_filter.type.16',
    AssetType.Head: 'asset_filter.type.17',
    AssetType.Face: 'asset_filter.type.18',
    AssetType.Gear: 'asset_filter.type.19',
    AssetType.Badge: 'asset_filter.type.21',
    AssetType.GroupEmblem: 'asset_filter.type.22',
    AssetType.Animation: 'asset_filter.type.24',
    AssetType.Arms: 'asset_filter.type.25',
    AssetType.Legs: 'asset_filter.type.26',
    AssetType.Torso: 'asset_filter.type.27',
    AssetType.RightArm: 'asset_filter.type.28',
    AssetType.LeftArm: 'asset_filter.type.29',
    AssetType.LeftLeg: 'asset_filter.type.30',
    AssetType.RightLeg: 'asset_filter.type.31',
    AssetType.Package: 'asset_filter.type.32',
    AssetType.YouTubeVideo: 'asset_filter.type.33',
    AssetType.GamePass: 'asset_filter.type.34',
    AssetType.App: 'asset_filter.type.35',
    AssetType.Code: 'asset_filter.type.37',
    AssetType.Plugin: 'asset_filter.type.38',
    AssetType.SolidModel: 'asset_filter.type.39',
    AssetType.MeshPart: 'asset_filter.type.40',
    AssetType.HairAccessory: 'asset_filter.type.41',
    AssetType.FaceAccessory: 'asset_filter.type.42',
    AssetType.NeckAccessory: 'asset_filter.type.43',
    AssetType.ShoulderAccessory: 'asset_filter.type.44',
    AssetType.FrontAccessory: 'asset_filter.type.45',
    AssetType.BackAccessory: 'asset_filter.type.46',
    AssetType.WaistAccessory: 'asset_filter.type.47',
    AssetType.ClimbAnimation: 'asset_filter.type.48',
    AssetType.DeathAnimation: 'asset_filter.type.49',
    AssetType.FallAnimation: 'asset_filter.type.50',
    AssetType.IdleAnimation: 'asset_filter.type.51',
    AssetType.JumpAnimation: 'asset_filter.type.52',
    AssetType.RunAnimation: 'asset_filter.type.53',
    AssetType.SwimAnimation: 'asset_filter.type.54',
    AssetType.WalkAnimation: 'asset_filter.type.55',
    AssetType.PoseAnimation: 'asset_filter.type.56',
    AssetType.EarAccessory: 'asset_filter.type.57',
    AssetType.EyeAccessory: 'asset_filter.type.58',
    AssetType.LocalizationTableManifest: 'asset_filter.type.59',
    AssetType.LocalizationTableTranslation: 'asset_filter.type.60',
    AssetType.EmoteAnimation: 'asset_filter.type.61',
    AssetType.Video: 'asset_filter.type.62',
    AssetType.TexturePack: 'asset_filter.type.63',
    AssetType.TShirtAccessory: 'asset_filter.type.64',
    AssetType.ShirtAccessory: 'asset_filter.type.65',
    AssetType.PantsAccessory: 'asset_filter.type.66',
    AssetType.JacketAccessory: 'asset_filter.type.67',
    AssetType.SweaterAccessory: 'asset_filter.type.68',
    AssetType.ShortsAccessory: 'asset_filter.type.69',
    AssetType.LeftShoeAccessory: 'asset_filter.type.70',
    AssetType.RightShoeAccessory: 'asset_filter.type.71',
    AssetType.DressSkirtAccessory: 'asset_filter.type.72',
    AssetType.FontFamily: 'asset_filter.type.73',
    AssetType.FontFace: 'asset_filter.type.74',
    AssetType.MeshHiddenSurfaceRemoval: 'asset_filter.type.75',
    AssetType.EyebrowAccessory: 'asset_filter.type.76',
    AssetType.EyelashAccessory: 'asset_filter.type.77',
    AssetType.MoodAnimation: 'asset_filter.type.78',
    AssetType.DynamicHead: 'asset_filter.type.79',
    AssetType.CodeSnippet: 'asset_filter.type.80',
}
"""The translation identifier of each type's name."""


def category_label(category: str) -> str:
    """The name of a category of the type filter."""
    return tr(_CATEGORY_NAMES[category])


def asset_type_display_name(type_id: TypeFilter) -> str:
    """The name of an asset type, or of a virtual type, as filters and the table show it."""
    return tr(_TYPE_NAMES[type_id]) if type_id in _TYPE_NAMES else str(type_id)


CONTENT_TYPES: Final[Mapping[AssetContent, AssetType]] = {
    AssetContent.IMAGE: AssetType.Image,
    AssetContent.MESH: AssetType.Mesh,
    AssetContent.AUDIO: AssetType.Audio,
}
"""The asset type a payload's content is listed as, when it overrides the declared one."""


def asset_type_label(asset_type: int, content: AssetContent | None = None) -> str:
    """An asset's type as the table shows it: what its payload holds instead, or its type's name."""
    if content is AssetContent.DOCUMENT:
        return tr('ui.cache.cache_viewer.rbxm_rbxmx')
    if content is AssetContent.JSON:
        return asset_type_display_name(JSON_FILTER)
    shown = CONTENT_TYPES.get(content, asset_type) if content is not None else asset_type
    if shown in AssetType:
        return asset_type_display_name(shown)
    return tr('cache.asset_type.unknown', type_id=asset_type)


def record_type_label(asset: Mapping[str, object]) -> str:
    """An asset record's type as the table shows it, or its type name if it has no type ID."""
    asset_type = asset.get('type')
    if not isinstance(asset_type, int):
        return str(asset.get('type_name') or '')
    return asset_type_label(asset_type, entry_content(asset))
