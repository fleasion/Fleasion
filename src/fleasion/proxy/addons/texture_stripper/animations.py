"""Rig-matched animation replacements.

An R6 animation played on an R15 character, or the reverse, breaks. A
replacement therefore also gets a copy retargeted to the other rig, as a
KeyframeSequence and as a CurveAnimation, so the CDN feature can serve
whichever matches the original Roblox asked for.
"""

from __future__ import annotations

from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from libfleasion.animation import Rig

from fleasion.utils import APP_CACHE_DIR, format_count, log_buffer
from fleasion.utils.animation.rig import PLAYER_RIGS
from fleasion.utils.derived import derived_path
lazy from libfleasion import animation

from .boundary import BEST_EFFORT_ERRORS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable


#
# Retargeting
#


def write_rig_converted_animation(source: Path, out_path: Path, target_rig: Rig) -> None:
    """Write ``source`` retargeted to ``target_rig`` as a KeyframeSequence."""
    animation.convert_rig(source, target_rig, out=out_path)


def write_curve_converted_animation(source: Path, out_path: Path, target_rig: Rig) -> None:
    """Write ``source`` for ``target_rig`` as a CurveAnimation, retargeting it if it moves the other rig."""
    if animation.detect_rig(source) in {Rig.UNKNOWN, target_rig}:
        animation.to_curves(source, out=out_path)
        return
    animation.to_curves(animation.convert_rig(source, target_rig), out=out_path)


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
        self._replacement_rigs: dict[str, Rig] = {}
        self._converted: dict[str, str] = {}

    def detect_replacement_rig(self, local_path: str) -> Rig:
        """Detect and cache the rig type of a local replacement animation file."""
        with self._lock:
            if local_path in self._replacement_rigs:
                return self._replacement_rigs[local_path]
        try:
            rig = animation.detect_rig(Path(local_path))
        except BEST_EFFORT_ERRORS:
            rig = Rig.UNKNOWN
        with self._lock:
            self._replacement_rigs[local_path] = rig
        return rig

    def converted(self, local_path: str, target_rig: Rig) -> str | None:
        """Return a KeyframeSequence copy of ``local_path`` for ``target_rig``."""
        return self._converted_copy(
            local_path, target_rig, suffix='', writer=write_rig_converted_animation
        )

    def converted_curve(self, local_path: str, target_rig: Rig) -> str | None:
        """Return a CurveAnimation copy of ``local_path`` for ``target_rig``."""
        return self._converted_copy(
            local_path, target_rig, suffix='_curve', writer=write_curve_converted_animation
        )

    def _converted_copy(
        self,
        local_path: str,
        target_rig: Rig,
        *,
        suffix: str,
        writer: Callable[[Path, Path, Rig], None],
    ) -> str | None:
        """Return a cached converted copy, creating it on first use."""
        path = Path(local_path)

        # Copies are named after the source's metadata, so an edited file gets a new copy
        try:
            out_path = derived_path(
                self.cache_dir, path, tag=f'{target_rig}{suffix}', suffix='.rbxmx'
            )
        except OSError:
            return None
        cache_key = out_path.name
        with self._lock:
            known = self._converted.get(cache_key)
        if known is not None and Path(known).exists():
            return known
        if out_path.exists():
            with self._lock:
                self._converted[cache_key] = str(out_path)
            return str(out_path)

        kind = 'CurveAnimation ' if suffix else ''
        try:
            writer(path, out_path, target_rig)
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
            rig = animation.detect_rig(Path(local_path))
            if rig == Rig.UNKNOWN:
                continue
            with self._lock:
                self._replacement_rigs[local_path] = rig

            # A KeyframeSequence for the other rig, and a CurveAnimation for
            # both, since a CurveAnimation original must get one back
            for target_rig in PLAYER_RIGS:
                if target_rig != rig:
                    self.converted(local_path, target_rig)
            for target_rig in PLAYER_RIGS:
                self.converted_curve(local_path, target_rig)
            converted += 1
        log_buffer.log(
            'AnimConv',
            f'Pre-conversion complete: {format_count(converted, "animation")} processed',
        )
