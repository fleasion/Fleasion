"""Roblox asset types, by the IDs Roblox's APIs give them.

Config parsing, the cache and the proxy all name asset types with
`AssetType`, so a type Roblox adds only needs to be listed here. IDs Roblox
adds later still turn up in requests and the cache index, so code that
reads an ID from outside keeps it as an ``int`` and asks `AssetType.of` for
the member.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Final


class AssetType(IntEnum):
    """A Roblox asset type, by its ID.

    Members keep the names Roblox's ``Enum.AssetType`` gives them, such as
    ``TShirt`` or ``TexturePack``, which `name` gives. Being an `IntEnum`,
    a member equals its ID, so a plain ``int`` from a request or the cache
    index compares and hashes the same as the member, and ``id in
    AssetType`` tells whether an ID is known.
    """

    Image = 1
    TShirt = 2
    Audio = 3
    Mesh = 4
    Lua = 5
    HTML = 6
    Text = 7
    Hat = 8
    Place = 9
    Model = 10
    Shirt = 11
    Pants = 12
    Decal = 13
    Avatar = 16
    Head = 17
    Face = 18
    Gear = 19
    Badge = 21
    GroupEmblem = 22
    Animation = 24
    Arms = 25
    Legs = 26
    Torso = 27
    RightArm = 28
    LeftArm = 29
    LeftLeg = 30
    RightLeg = 31
    Package = 32
    YouTubeVideo = 33
    GamePass = 34
    App = 35
    Code = 37
    Plugin = 38
    SolidModel = 39
    MeshPart = 40
    HairAccessory = 41
    FaceAccessory = 42
    NeckAccessory = 43
    ShoulderAccessory = 44
    FrontAccessory = 45
    BackAccessory = 46
    WaistAccessory = 47
    ClimbAnimation = 48
    DeathAnimation = 49
    FallAnimation = 50
    IdleAnimation = 51
    JumpAnimation = 52
    RunAnimation = 53
    SwimAnimation = 54
    WalkAnimation = 55
    PoseAnimation = 56
    EarAccessory = 57
    EyeAccessory = 58
    LocalizationTableManifest = 59
    LocalizationTableTranslation = 60
    EmoteAnimation = 61
    Video = 62
    TexturePack = 63
    TShirtAccessory = 64
    ShirtAccessory = 65
    PantsAccessory = 66
    JacketAccessory = 67
    SweaterAccessory = 68
    ShortsAccessory = 69
    LeftShoeAccessory = 70
    RightShoeAccessory = 71
    DressSkirtAccessory = 72
    FontFamily = 73
    FontFace = 74
    MeshHiddenSurfaceRemoval = 75
    EyebrowAccessory = 76
    EyelashAccessory = 77
    MoodAnimation = 78
    DynamicHead = 79
    CodeSnippet = 80

    @classmethod
    def of(cls, type_id: int) -> AssetType | None:
        """The member with an ID, or None for an ID this does not know."""
        return cls(type_id) if type_id in cls else None

    @classmethod
    def from_name(cls, name: str) -> AssetType | None:
        """The member a name stands for, in any case, such as ``'texturepack'``, or None."""
        return _BY_NAME.get(name.strip().lower())

    @property
    def is_animation(self) -> bool:
        """Whether the type is an animation: the plain one, or one an avatar plays for a state."""
        return self in ANIMATION_TYPES


_BY_NAME: Final[dict[str, AssetType]] = {member.name.lower(): member for member in AssetType}
"""Each member by its lowercase name, as config keys and batch ``assetType`` fields spell it."""

ANIMATION_TYPES: Final = frozenset(
    {
        AssetType.Animation,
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
    }
)
"""The animation types, which replacement rules for animations match."""
