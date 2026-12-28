"""FastFlag manager — writes/restores ClientAppSettings.json.

Mirrors the 18 allowlisted flags from Fishstrap's ``FastFlagManager.cs``
and ``FastFlagsViewModel.cs``.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or sys.platform.startswith('linux'):
    from fleasion.utils.linux import desktop as platform_linux

if TYPE_CHECKING:
    from collections.abc import Mapping

from fleasion.utils import format_count, log_buffer
from fleasion.utils.formats.json_types import JsonObject, as_json_object

from .originals import OriginalFile, is_write_refusal
from .stash_paths import resource_stash_dir

# Preset flag name mapping (mirrors Fishstrap PresetFlags)

PRESET_FLAGS: dict[str, str] = {
    'Rendering.ManualFullscreen': 'FFlagHandleAltEnterFullscreenManually',
    'Rendering.DisableScaling': 'DFFlagDisableDPIScale',
    'Rendering.MSAA': 'FIntDebugForceMSAASamples',
    'Rendering.FRMQualityOverride': 'DFIntDebugFRMQualityLevelOverride',
    'Rendering.Mode.DisableD3D11': 'FFlagDebugGraphicsDisableDirect3D11',
    'Rendering.Mode.D3D11': 'FFlagDebugGraphicsPreferD3D11',
    'Rendering.Mode.Vulkan': 'FFlagDebugGraphicsPreferVulkan',
    'Rendering.Mode.OpenGL': 'FFlagDebugGraphicsPreferOpenGL',
    'Geometry.MeshLOD.Static': 'DFIntCSGLevelOfDetailSwitchingDistanceStatic',
    'Geometry.MeshLOD.L0': 'DFIntCSGLevelOfDetailSwitchingDistance',
    'Geometry.MeshLOD.L12': 'DFIntCSGLevelOfDetailSwitchingDistanceL12',
    'Geometry.MeshLOD.L23': 'DFIntCSGLevelOfDetailSwitchingDistanceL23',
    'Geometry.MeshLOD.L34': 'DFIntCSGLevelOfDetailSwitchingDistanceL34',
    'Rendering.TextureQuality.OverrideEnabled': 'DFFlagTextureQualityOverrideEnabled',
    'Rendering.TextureQuality.Level': 'DFIntTextureQualityOverride',
}

# Additional standalone toggles not in the preset dict above
EXTRA_FLAGS: dict[str, str] = {
    'grey_sky': 'FFlagDebugSkyGray',
    'pause_voxelizer': 'DFFlagDebugPauseVoxelizer',
    'grass_max': 'FIntFRMMaxGrassDistance',
    'grass_min': 'FIntFRMMinGrassDistance',
    'grass_motion': 'FIntGrassMovementReducedMotionFactor',
}

CLIENT_SETTINGS_REL = Path('ClientSettings') / 'ClientAppSettings.json'
APPLEBLOX_CLIENT_SETTINGS_REL = Path('MacOS') / 'ClientSettings' / 'ClientAppSettings.json'
SOBER_CONFIG_BACKUP_REL = Path('sober_config.json')

LOD_LEVELS = ('L0', 'L12', 'L23', 'L34')


type FlagValue = str | bool | int


def _setting_str(settings: Mapping[str, object], key: str, default: str) -> str:
    value = settings.get(key, default)
    return value if isinstance(value, str) else default


def _int_value(value: object) -> int:
    if not isinstance(value, int | float | str | bytes | bytearray):
        msg = 'FastFlag setting must be numeric'
        raise TypeError(msg)
    return int(value)


def _clear_read_only(path: Path) -> None:
    """Clear the read-only attribute on an existing file."""
    if not path.exists():
        return
    current_mode = path.stat().st_mode
    if current_mode & stat.S_IWRITE:
        return
    path.chmod(current_mode | stat.S_IWRITE)


def _is_read_only(path: Path) -> bool:
    try:
        return path.exists() and not bool(path.stat().st_mode & stat.S_IWRITE)
    except OSError:
        return False


def _restore_read_only(path: Path) -> None:
    try:
        if path.exists():
            path.chmod(path.stat().st_mode & ~stat.S_IWRITE)
    except OSError:
        pass


def _sober_config_path_for_resource_dir(roblox_dir: Path) -> Path | None:
    if not sys.platform.startswith('linux'):
        return None
    try:
        return (
            platform_linux.SOBER_CONFIG_FILE
            if platform_linux.is_sober_resource_dir(roblox_dir)
            else None
        )
    except ImportError, AttributeError, OSError:
        return None


def client_settings_targets_for_resource_dir(
    roblox_dir: Path,
) -> list[tuple[Path, Path]]:
    """Return live settings files and their per-install stash-relative paths."""
    targets = [(roblox_dir / CLIENT_SETTINGS_REL, CLIENT_SETTINGS_REL)]
    if (
        sys.platform == 'darwin'
        and roblox_dir.name == 'Resources'
        and roblox_dir.parent.name == 'Contents'
        and roblox_dir.parent.parent.suffix == '.app'
    ):
        targets.append(
            (
                roblox_dir.parent / 'MacOS' / CLIENT_SETTINGS_REL,
                APPLEBLOX_CLIENT_SETTINGS_REL,
            )
        )
    return targets


def client_settings_paths_for_resource_dir(roblox_dir: Path) -> list[Path]:
    return [path for path, _stash_rel in client_settings_targets_for_resource_dir(roblox_dir)]


def _sober_flag_value(value: str) -> FlagValue:
    lowered = value.lower()
    if lowered == 'true':
        return True
    if lowered == 'false':
        return False
    try:
        return int(value)
    except ValueError:
        return value


def _claim_unrecorded_settings(original: OriginalFile, own_content: bytes) -> None:
    """Recognize a settings file that a crash of an older version left behind.

    Those versions kept no record of a file they created, so it would otherwise
    be taken for the user's own.
    """
    live = original.live
    if not original.recorded and live.is_file() and live.read_bytes() == own_content:
        original.mark_created()


def _read_sober_config(path: Path) -> JsonObject | None:
    """Return the settings in a Sober config, or None if it is missing or damaged."""
    try:
        value: object = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError:
        return None
    return as_json_object(value)


def _write_sober_config(original: OriginalFile, flags: dict[str, str]) -> None:
    sober_config = original.live
    config_payload = _read_sober_config(sober_config)
    if config_payload is None:
        # Restoring keeps what this file holds, so it can't start out with only flags
        config_payload = _read_sober_config(original.backup) or {}
    config_payload['fflags'] = {key: _sober_flag_value(value) for key, value in flags.items()}
    restore_read_only = _is_read_only(sober_config)
    try:
        original.write(json.dumps(config_payload, indent=2).encode('utf-8'))
    finally:
        if restore_read_only:
            _restore_read_only(sober_config)


def _read_flags(path: Path) -> JsonObject:
    try:
        value: object = json.loads(path.read_text(encoding='utf-8'))
    except UnicodeDecodeError, json.JSONDecodeError:
        return {}
    return as_json_object(value) or {}


def _merge_bootstrapper_flag_file(original: OriginalFile, flags: dict[str, str]) -> bool:
    target = original.live
    existing = _read_flags(target)
    merged = {**existing, **flags}
    if merged == existing:
        return False

    # The next normal write would otherwise take the merged file for the original
    original.record()
    target.parent.mkdir(parents=True, exist_ok=True)
    _clear_read_only(target)
    temporary = target.with_name(f'.{target.name}.fleasion-{os.getpid()}.tmp')
    try:
        temporary.write_text(json.dumps(merged, indent=2), encoding='utf-8')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _restore_sober_config(original: OriginalFile) -> None:
    """Put back the user's flags, keeping the other settings as Sober has them now."""
    if not original.recorded:
        return

    try:
        current = _read_sober_config(original.live)
    except OSError:
        if not original.backup.exists():
            raise
        current = None
    backup = _read_sober_config(original.backup)

    if original.backup.exists() and (current is None or backup is None):
        original.restore()
        return
    if current is None:
        original.forget()
        return

    before = backup or {}
    restored = {name: value for name, value in current.items() if name != 'fflags'}
    if 'fflags' in before:
        restored['fflags'] = before['fflags']

    # Nothing else changed, so the file can come back exactly as it was
    if restored == before:
        original.restore()
        return

    sober_config = original.live
    restore_read_only = _is_read_only(sober_config)
    _clear_read_only(sober_config)
    try:
        sober_config.write_text(json.dumps(restored, indent=2), encoding='utf-8')
    finally:
        if restore_read_only:
            _restore_read_only(sober_config)
    original.forget()


class FastFlagManager:
    """Builds and writes ``ClientAppSettings.json`` from a UI settings dict."""

    def __init__(self, roblox_dirs: list[Path], stash_dir: Path) -> None:
        self._roblox_dirs = roblox_dirs
        self._stash_dir = stash_dir
        self._launch_flags: dict[Path, dict[str, str]] = {}
        """The flags Fleasion last put in each launch settings file it shares."""

    def update_roblox_dirs(self, roblox_dirs: list[Path]) -> None:
        """Replace the Roblox resource roots used for subsequent flag operations."""
        self._roblox_dirs = roblox_dirs

    def _sober_originals(self) -> list[tuple[Path, OriginalFile]]:
        """Return Sober's resource roots with their record of its one shared config."""
        originals: list[tuple[Path, OriginalFile]] = []
        for roblox_dir in self._roblox_dirs:
            sober_config = _sober_config_path_for_resource_dir(roblox_dir)
            if sober_config is not None:
                backup = resource_stash_dir(self._stash_dir, roblox_dir) / SOBER_CONFIG_BACKUP_REL
                originals.append((roblox_dir, OriginalFile.with_backup(sober_config, backup)))
        return originals

    def _launch_settings_content(self, target: Path, flags: dict[str, str]) -> bytes:
        """Put ``flags`` among the ones a bootstrapper wrote to its launch settings."""
        previous = self._launch_flags.get(target, {})
        kept = {
            name: value
            for name, value in (_read_flags(target) if target.is_file() else {}).items()
            if name not in previous or previous[name] != value
        }
        return json.dumps({**kept, **flags}, indent=2).encode('utf-8')

    # Public API

    def build_json(self, settings: Mapping[str, object]) -> dict[str, str]:
        """Convert a UI settings dict into the flags dict that becomes ClientAppSettings.json."""
        flags: dict[str, str] = {}

        # Rendering Mode
        mode = _setting_str(settings, 'rendering_mode', 'Default')
        if mode != 'Default':
            flag_key = f'Rendering.Mode.{mode}'
            if flag_key in PRESET_FLAGS:
                flags[PRESET_FLAGS[flag_key]] = 'True'
            # Vulkan and OpenGL require disabling D3D11
            if mode in {'Vulkan', 'OpenGL'}:
                flags[PRESET_FLAGS['Rendering.Mode.DisableD3D11']] = 'True'

        # MSAA
        msaa = _setting_str(settings, 'msaa', 'Default')
        if msaa != 'Default':
            # Strip "x" suffix and any "(Lowest)"/"(Highest)" suffix (e.g., "1x (Lowest)" -> "1")
            msaa_val = msaa.replace('x', '').split(' ')[0]
            flags[PRESET_FLAGS['Rendering.MSAA']] = msaa_val

        # Toggles
        if settings.get('disable_dpi_scale'):
            flags[PRESET_FLAGS['Rendering.DisableScaling']] = 'True'

        if settings.get('alt_enter_fullscreen'):
            flags[PRESET_FLAGS['Rendering.ManualFullscreen']] = 'True'

        # Texture Quality
        tex = _setting_str(settings, 'texture_quality', 'Default')
        if tex != 'Default':
            # Extract numeric value from "Level X" or "Level X (Lowest/Highest)" format
            tex_val = tex.replace('Level ', '').split(' ')[0]
            flags[PRESET_FLAGS['Rendering.TextureQuality.OverrideEnabled']] = 'True'
            flags[PRESET_FLAGS['Rendering.TextureQuality.Level']] = tex_val

        # Mesh LOD (mirrors Fishstrap MeshQuality setter)
        # Slider: 0 = Default (no flag), 1 = Level 0, 2 = Level 1, 3 = Level 2, 4 = Level 3
        if settings.get('mesh_lod_enabled'):
            level = _int_value(settings.get('mesh_lod', 4))
            if level > 0:  # 0 = Default means no flag written
                level = max(1, min(level, len(LOD_LEVELS)))  # 1-4 maps to Level 0-3
                for i, lod_name in enumerate(LOD_LEVELS):
                    lod_value = max(0, min(level - 1 - i, 3))
                    flags[PRESET_FLAGS[f'Geometry.MeshLOD.{lod_name}']] = str(lod_value)
                flags[PRESET_FLAGS['Geometry.MeshLOD.Static']] = str(level - 1)  # Store as 0-3

        # FRM Quality Override
        # Slider: 0 = Default (no flag), 1-21 = quality level
        if settings.get('frm_quality_enabled'):
            val = _int_value(settings.get('frm_quality', 21))
            if val > 0:  # 0 = Default means no flag written
                flags[PRESET_FLAGS['Rendering.FRMQualityOverride']] = str(val)

        # Extra standalone flags
        if settings.get('grey_sky'):
            flags[EXTRA_FLAGS['grey_sky']] = 'True'
        if settings.get('pause_voxelizer'):
            flags[EXTRA_FLAGS['pause_voxelizer']] = 'True'

        for key in ('grass_max', 'grass_min', 'grass_motion'):
            val = settings.get(key)
            if val not in {None, ''}:
                flags[EXTRA_FLAGS[key]] = str(_int_value(val))

        return flags

    def write(self, settings: Mapping[str, object]) -> set[Path]:
        """Build flags and write settings, returning dirs blocked by permissions."""
        flags = self.build_json(settings)
        content = json.dumps(flags, indent=2).encode('utf-8') if flags else b'{}'

        written_dirs = 0
        failed = 0
        failed_dirs: set[Path] = set()

        for roblox_dir in self._roblox_dirs:
            install_stash = resource_stash_dir(self._stash_dir, roblox_dir)
            wrote_dir = False
            for dst, stash_rel in client_settings_targets_for_resource_dir(roblox_dir):
                original = OriginalFile.with_backup(dst, install_stash / stash_rel)
                launch_target = stash_rel == APPLEBLOX_CLIENT_SETTINGS_REL
                try:
                    _claim_unrecorded_settings(original, content)
                    original.write(
                        self._launch_settings_content(dst, flags) if launch_target else content
                    )
                except OSError as exc:
                    failed += 1
                    if is_write_refusal(exc):
                        failed_dirs.add(roblox_dir)
                    log_buffer.log('FastFlags', f'Failed writing {dst}: {exc}')
                else:
                    wrote_dir = True
                    if launch_target:
                        self._launch_flags[dst] = flags

            if wrote_dir:
                written_dirs += 1

        # Sober's roots share one config, so only one of them may keep its original
        sober_originals = self._sober_originals()
        if sober_originals:
            roblox_dir, original = next(
                (item for item in sober_originals if item[1].recorded), sober_originals[0]
            )
            try:
                _write_sober_config(original, flags)
            except OSError as exc:
                failed += 1
                if is_write_refusal(exc):
                    failed_dirs.add(roblox_dir)
                log_buffer.log(
                    'FastFlags',
                    f'Failed writing Sober config {original.live}: {exc}',
                )

        message = f'Wrote {format_count(len(flags), "flag")} to {format_count(written_dirs, "Roblox dir")}'
        if failed:
            message += f'; skipped {format_count(failed, "Roblox dir")} because of errors'
        log_buffer.log('FastFlags', message)
        return failed_dirs

    def reassert_macos_bootstrapper_flags(self, settings: Mapping[str, object]) -> int:
        """Merge Fleasion flags into settings rewritten just before a macOS launch.

        AppleBlox removes and recreates ``Contents/MacOS/ClientSettings`` during
        every launch. A normal Fleasion write usually recorded its original by
        then. Before the first one, AppleBlox's file is recorded without
        Fleasion's flags.
        """
        if sys.platform != 'darwin':
            return 0

        flags = self.build_json(settings)
        if not flags:
            return 0

        updated_count = 0
        for roblox_dir in self._roblox_dirs:
            if not (
                roblox_dir.name == 'Resources'
                and roblox_dir.parent.name == 'Contents'
                and roblox_dir.parent.parent.suffix == '.app'
            ):
                continue

            target = roblox_dir.parent / 'MacOS' / CLIENT_SETTINGS_REL
            if not target.is_file():
                continue

            backup = resource_stash_dir(self._stash_dir, roblox_dir) / APPLEBLOX_CLIENT_SETTINGS_REL
            try:
                updated = _merge_bootstrapper_flag_file(
                    OriginalFile.with_backup(target, backup), flags
                )
            except (PermissionError, OSError) as exc:
                log_buffer.log(
                    'FastFlags',
                    f'Failed to merge Fleasion flags into bootstrapper launch settings '
                    f'{target}: {exc}',
                )
            else:
                self._launch_flags[target] = flags
                updated_count += int(updated)

        if updated_count:
            log_buffer.log(
                'FastFlags',
                f'Merged {format_count(flags, "Fleasion flag")} into '
                f'{format_count(updated_count, "bootstrapper launch settings file")}',
            )
        return updated_count

    def restore(self) -> None:
        """Undo Fleasion's ``ClientAppSettings.json`` in every Roblox dir."""
        restored = 0
        failed = 0

        for roblox_dir in self._roblox_dirs:
            install_stash = resource_stash_dir(self._stash_dir, roblox_dir)
            restored_dir = False
            for dst, stash_rel in client_settings_targets_for_resource_dir(roblox_dir):
                original = OriginalFile.with_backup(dst, install_stash / stash_rel)
                try:
                    restored_target = original.restore()
                except OSError as exc:
                    failed += 1
                    log_buffer.log('FastFlags', f'Failed restoring {dst}: {exc}')
                else:
                    restored_dir = restored_dir or restored_target
                    self._launch_flags.pop(dst, None)
            if restored_dir:
                restored += 1

        # Older versions kept a backup per root, and only the first is the original
        for _roblox_dir, original in reversed(self._sober_originals()):
            try:
                _restore_sober_config(original)
            except OSError as exc:
                failed += 1
                log_buffer.log(
                    'FastFlags',
                    f'Failed restoring Sober config {original.live}: {exc}',
                )

        message = 'Restored ClientAppSettings.json'
        if failed:
            message += f' in {format_count(restored, "Roblox dir")}; skipped {format_count(failed, "Roblox dir")} because of errors'
        log_buffer.log('FastFlags', message)
