"""Rig-matched animation replacements.

An R6 animation played on an R15 character, or the reverse, breaks. A
replacement therefore also gets a copy retargeted to the other rig, as a
KeyframeSequence and as a CurveAnimation, so the CDN feature can serve
whichever matches the original Roblox asked for.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Final

from fleasion.proxy.roblox_metadata import strip_roblox_metadata
from fleasion.utils import APP_CACHE_DIR, format_count, log_buffer

from . import converters
from .boundary import BEST_EFFORT_ERRORS

if TYPE_CHECKING:
    import xml.etree.ElementTree as ET
    from collections.abc import Callable, Iterable

# Virtual rig-filter type keys and the original rig each one requires
VIRTUAL_ANIM_RIG: Final = {
    'R6Animation': 'R6',
    'R15Animation': 'R15',
    'NonPlayerAnimation': 'unknown',
}

RIGS: Final = ('R6', 'R15')


def read_replacement_bytes(path: Path) -> bytes | None:
    try:
        return strip_roblox_metadata(path, path.read_bytes())
    except OSError:
        return None


def read_replacement_prefix(path: Path, size: int) -> bytes | None:
    """Read the start of a replacement, past any Roblox metadata header."""
    if path.suffix.lower() in {'', '.bin'}:
        content = read_replacement_bytes(path)
        return content[:size] if content is not None else None
    try:
        with path.open('rb') as source:
            return source.read(size)
    except OSError:
        return None


def looks_like_animation(head: bytes) -> bool:
    return head.startswith(b'<roblox!') or b'KeyframeSequence' in head or b'CurveAnimation' in head


#
# Retargeting
#


def _keyframes(root: ET.Element, context: str) -> list[ET.Element]:
    sequence = root.find("Item[@class='KeyframeSequence']")
    if sequence is None:
        msg = f'No KeyframeSequence found{context}'
        raise ValueError(msg)
    keyframes = sequence.findall("Item[@class='Keyframe']")
    if not keyframes:
        msg = f'No Keyframes found{context}'
        raise ValueError(msg)
    return keyframes


def _as_keyframe_xml(data: bytes, *, binary: bool) -> bytes:
    xml_data = converters.rbxm_to_rbxmx(data) if binary else data
    if b'CurveAnimation' in xml_data:
        xml_data = converters.curve_anim_to_keyframe_xml(xml_data)
    return xml_data


def write_rig_converted_animation(data: bytes, out_path: Path, target_rig: str) -> None:
    """Write ``data`` retargeted to ``target_rig`` as a KeyframeSequence."""
    xml_data = _as_keyframe_xml(data, binary=data[:8] == b'<roblox!')
    root = converters.parse_xml(converters.sanitize_xml(xml_data))
    etree = converters.element_tree(root)
    for keyframe in _keyframes(root, ''):
        converters.convert_keyframe(keyframe, target_rig)
    etree.write(str(out_path), encoding='utf-8', xml_declaration=True)


def write_curve_converted_animation(data: bytes, out_path: Path, target_rig: str) -> None:
    """Write ``data`` for ``target_rig`` as a CurveAnimation.

    Pipeline: source -> XML (if binary) -> KeyframeSequence (if CurveAnimation)
    -> rig-convert if needed -> CurveAnimation
    """
    xml_data = _as_keyframe_xml(data, binary=data[:10].startswith(b'<roblox!\x89\xff'))
    source_rig = converters.detect_rig(xml_data)
    if source_rig not in {'unknown', target_rig}:
        root = converters.parse_xml(converters.sanitize_xml(xml_data))
        for keyframe in _keyframes(root, ' after curve conversion'):
            converters.convert_keyframe(keyframe, target_rig)
        buffer = io.BytesIO()
        converters.element_tree(root).write(buffer, encoding='utf-8', xml_declaration=True)
        xml_data = buffer.getvalue()
    out_path.write_bytes(converters.keyframe_to_curve_anim(xml_data))


#
# Rig cache
#


class AnimationRigs:
    """Detected rigs of replacement files and their retargeted copies.

    Conversions write files, so this keeps its own lock instead of holding the
    route table's while they run.
    """

    def __init__(self, cache_dir: Path = APP_CACHE_DIR / 'rig_converted') -> None:
        self.cache_dir = cache_dir
        self._lock = Lock()
        self._replacement_rigs: dict[str, str] = {}
        self._converted: dict[str, str] = {}

    def detect_replacement_rig(self, local_path: str) -> str:
        """Detect and cache the rig type of a local replacement animation file."""
        with self._lock:
            if local_path in self._replacement_rigs:
                return self._replacement_rigs[local_path]
        try:
            path = Path(local_path)
            rig = converters.detect_rig(strip_roblox_metadata(path, path.read_bytes()))
        except BEST_EFFORT_ERRORS:
            rig = 'unknown'
        with self._lock:
            self._replacement_rigs[local_path] = rig
        return rig

    def converted(self, local_path: str, target_rig: str, data: bytes | None = None) -> str | None:
        """Return a KeyframeSequence copy of ``local_path`` for ``target_rig``."""
        return self._converted_copy(
            local_path, target_rig, data, suffix='', writer=write_rig_converted_animation
        )

    def converted_curve(
        self, local_path: str, target_rig: str, data: bytes | None = None
    ) -> str | None:
        """Return a CurveAnimation copy of ``local_path`` for ``target_rig``."""
        return self._converted_copy(
            local_path, target_rig, data, suffix='_curve', writer=write_curve_converted_animation
        )

    def _converted_copy(
        self,
        local_path: str,
        target_rig: str,
        data: bytes | None,
        *,
        suffix: str,
        writer: Callable[[bytes, Path, str], None],
    ) -> str | None:
        """Return a cached converted copy, creating it on first use."""
        path = Path(local_path)
        if not path.exists():
            return None
        try:
            if data is None:
                data = strip_roblox_metadata(path, path.read_bytes())
        except OSError:
            return None

        # Copies are keyed by content, so an edited file gets a new copy
        cache_key = f'{hashlib.sha256(data).hexdigest()[:16]}_{target_rig}{suffix}'
        with self._lock:
            known = self._converted.get(cache_key)
        if known is not None and Path(known).exists():
            return known
        out_path = self.cache_dir / f'{cache_key}.rbxmx'
        if out_path.exists():
            with self._lock:
                self._converted[cache_key] = str(out_path)
            return str(out_path)

        kind = 'CurveAnimation ' if suffix else ''
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            writer(data, out_path, target_rig)
        except BEST_EFFORT_ERRORS as exc:
            label = 'CurveAnim conversion' if suffix else 'Conversion'
            log_buffer.log('AnimConv', f'{label} failed for {path.name} -> {target_rig}: {exc}')
            return None
        with self._lock:
            self._converted[cache_key] = str(out_path)
        log_buffer.log('AnimConv', f'Created {target_rig} {kind}version: {out_path.name}')
        return str(out_path)

    def preconvert(self, local_paths: Iterable[str]) -> None:
        """Detect each animation's rig and create its copies for both rigs ahead of use."""
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        converted = 0
        for local_path in local_paths:
            path = Path(local_path)
            data = read_replacement_bytes(path) if path.exists() else None
            if data is None:
                continue
            rig = converters.detect_rig(data)
            if rig == 'unknown':
                continue
            with self._lock:
                self._replacement_rigs[local_path] = rig

            # A KeyframeSequence for the other rig, and a CurveAnimation for
            # both, since a CurveAnimation original must get one back
            for target_rig in RIGS:
                if target_rig != rig:
                    self.converted(local_path, target_rig, data=data)
            for target_rig in RIGS:
                self.converted_curve(local_path, target_rig, data=data)
            converted += 1
        log_buffer.log(
            'AnimConv',
            f'Pre-conversion complete: {format_count(converted, "animation")} processed',
        )
