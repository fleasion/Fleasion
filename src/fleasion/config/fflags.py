"""Validate custom FastFlags, their folders and the hotkeys bound to them."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, TypeGuard, TypeIs

from .values import json_list, json_object

if TYPE_CHECKING:
    from fleasion.utils.formats.json_types import JsonObject, JsonValue

type Binding = dict[str, int | bool | str]
type ObjectCollection = list[object] | tuple[object, ...] | set[object]


#
# Hotkey limits
#

_LINUX_MAX_SCAN_CODE: Final = 0x2FF
"""Highest evdev key code a Linux binding may use."""

_WINDOWS_MAX_SCAN_CODE: Final = 0xFF
"""Highest scan code a Windows binding may use."""

_LINUX_MOUSE_BUTTONS: Final = frozenset({0x110, 0x111, 0x112, 0x113, 0x114})
"""Evdev codes of the mouse buttons a binding may use."""

_WINDOWS_MOUSE_BUTTONS: Final = frozenset({1, 2, 4, 5, 6})
"""Virtual mouse button codes a Windows binding may use."""

_KEY_KINDS: Final = ('key', 'mouse_button')
"""Binding kinds that carry a scan code."""

_WHEEL_PLATFORMS: Final = ('linux_evdev', 'windows')
"""Platforms that can bind the mouse wheel."""

_WHEEL_DIRECTIONS: Final = ('up', 'down')
"""Mouse wheel directions a binding may use."""

_WINDOWS_PLATFORMS: Final = (None, 'windows')
"""Platform tags of Windows bindings, including untagged ones from older builds."""

_MODIFIER_MASK: Final = 0x0F
"""Modifier bits a binding may set."""


#
# Shapes
#


def _is_mapping(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _is_collection(value: object) -> TypeIs[ObjectCollection]:
    return isinstance(value, list | tuple | set)


def _name(value: object) -> str:
    return str(value).strip()


def _sorted_names(values: ObjectCollection) -> list[str]:
    return sorted({name for value in values if (name := _name(value))}, key=str.casefold)


#
# Flags and folders
#


def custom_fflags(value: object) -> dict[str, str]:
    """FastFlag values by name, as the strings Roblox reads."""
    if not _is_mapping(value):
        return {}
    flags: dict[str, str] = {}
    for raw_name, raw_value in value.items():
        if not (name := _name(raw_name)):
            continue
        if isinstance(raw_value, bool):
            flags[name] = 'True' if raw_value else 'False'
        elif isinstance(raw_value, str):
            flags[name] = raw_value
        elif isinstance(raw_value, int | float):
            flags[name] = str(raw_value)
    return flags


def flag_names(value: object) -> list[str]:
    """Unique, non-empty names in case-insensitive order."""
    return _sorted_names(value) if _is_collection(value) else []


def fflag_folders(value: object) -> dict[str, list[str]]:
    """Folder members by folder name, with each flag in at most one folder."""
    if not _is_mapping(value):
        return {}
    folders: dict[str, list[str]] = {}
    assigned: set[str] = set()
    for raw_folder, raw_names in value.items():
        if not (folder := _name(raw_folder)) or not _is_collection(raw_names):
            continue
        members = set(folders.get(folder, []))
        for raw_name in raw_names:
            if (name := _name(raw_name)) and name not in assigned:
                members.add(name)
                assigned.add(name)
        folders[folder] = sorted(members, key=str.casefold)
    return folders


#
# Hotkeys
#


def _scan_code(value: object, maximum: int) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= maximum


def _wheel_binding(platform: object, direction: object, modifiers: int) -> Binding | None:
    if (
        not isinstance(platform, str)
        or not isinstance(direction, str)
        or platform not in _WHEEL_PLATFORMS
        or direction not in _WHEEL_DIRECTIONS
    ):
        return None
    return {
        'platform': platform,
        'kind': 'mouse_wheel',
        'direction': direction,
        'modifiers': modifiers,
    }


def _linux_binding(scan_code: object, kind: object, modifiers: int) -> Binding | None:
    if not _scan_code(scan_code, _LINUX_MAX_SCAN_CODE) or kind not in _KEY_KINDS:
        return None
    if kind == 'mouse_button' and scan_code not in _LINUX_MOUSE_BUTTONS:
        return None
    return {
        'platform': 'linux_evdev',
        **({'kind': 'mouse_button'} if kind == 'mouse_button' else {}),
        'scan_code': scan_code,
        'modifiers': modifiers,
    }


def _windows_binding(
    scan_code: object, kind: object, extended: object, modifiers: int, platform: object
) -> Binding | None:
    if not isinstance(extended, bool):
        return None
    if not _scan_code(scan_code, _WINDOWS_MAX_SCAN_CODE) or kind not in _KEY_KINDS:
        return None
    if kind == 'mouse_button' and scan_code not in _WINDOWS_MOUSE_BUTTONS:
        return None
    return {
        **({'platform': 'windows'} if platform == 'windows' else {}),
        **({'kind': 'mouse_button'} if kind == 'mouse_button' else {}),
        'scan_code': scan_code,
        'extended': extended,
        'modifiers': modifiers,
    }


def _binding(raw: object) -> Binding | None:
    """One valid physical binding for the platform hotkey services, if ``raw`` is one."""
    if not _is_mapping(raw):
        return None
    modifiers = raw.get('modifiers', 0)
    if not isinstance(modifiers, int) or isinstance(modifiers, bool) or modifiers & ~_MODIFIER_MASK:
        return None

    platform = raw.get('platform')
    kind = raw.get('kind', 'key')
    scan_code = raw.get('scan_code')
    if kind == 'mouse_wheel':
        return _wheel_binding(platform, raw.get('direction'), modifiers)
    if platform == 'linux_evdev':
        return _linux_binding(scan_code, kind, modifiers)
    if platform in _WINDOWS_PLATFORMS:
        extended = raw.get('extended', False)
        return _windows_binding(scan_code, kind, extended, modifiers, platform)
    return None


def keybinds(value: object) -> dict[str, Binding]:
    """Valid hotkey bindings by flag or folder name."""
    if not _is_mapping(value):
        return {}
    bindings: dict[str, Binding] = {}
    for raw_name, raw_binding in value.items():
        if (name := _name(raw_name)) and (binding := _binding(raw_binding)) is not None:
            bindings[name] = binding
    return bindings


def stored_keybinds(value: object) -> JsonObject:
    """``keybinds`` in the shape the settings file stores."""
    return {name: json_object(binding) for name, binding in keybinds(value).items()}


#
# Actions
#


def fflag_actions(value: object) -> dict[str, JsonObject]:
    """Named sets of FastFlag values, each with an optional hotkey."""
    if not _is_mapping(value):
        return {}
    actions: dict[str, JsonObject] = {}
    for raw_name, raw_action in value.items():
        if not (name := _name(raw_name)) or not _is_mapping(raw_action):
            continue
        if not (flags := custom_fflags(raw_action.get('flags', {}))):
            continue
        action: JsonObject = {'flags': json_object(flags)}
        if (binding := _binding(raw_action.get('keybind'))) is not None:
            action['keybind'] = json_object(binding)
        actions[name] = action
    return actions


#
# Stored forms
#


def stored_custom_fflags(value: object) -> JsonValue:
    return json_object(custom_fflags(value))


def stored_flag_names(value: object) -> JsonValue:
    return json_list(flag_names(value))


def stored_fflag_folders(value: object) -> JsonValue:
    return {folder: json_list(members) for folder, members in fflag_folders(value).items()}


def stored_fflag_actions(value: object) -> JsonValue:
    return json_object(fflag_actions(value))
