"""Decoding audio files into samples ready to play."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Self

lazy import numpy as np
lazy import soundfile as sf  # pyright: ignore[reportMissingTypeStubs]

if TYPE_CHECKING:
    from numpy.typing import NDArray

type Samples = NDArray[np.float32]
"""Stereo samples from -1 to 1, one row per frame."""


@dataclass(frozen=True, slots=True, eq=False)
class AudioClip:
    """A decoded sound, held in memory as stereo."""

    samples: Samples
    sample_rate: int

    @classmethod
    def decode(cls, data: bytes) -> Self:
        """Decode an MP3, OGG, WAV or FLAC file.

        Raises RuntimeError when it isn't one, or OSError when it can't be
        written to a temporary file for libsndfile.

        This takes most of a second for a long song, so call it off the GUI thread.
        """
        # Libsndfile knows a format by its header, and only tries a file without
        # a clean one, such as an MP3 cut mid-frame, when its name ends in .mp3
        with tempfile.NamedTemporaryFile(suffix='.mp3', delete_on_close=False) as file:
            file.write(data)
            file.close()
            decoded, sample_rate = sf.read(Path(file.name), dtype='float32', always_2d=True)
        samples: Samples = np.asarray(decoded, dtype=np.float32)

        # Mono plays on both sides, and surround is mixed down to mono first
        if samples.shape[1] > 2:
            samples = samples.mean(axis=1, keepdims=True)
        if samples.shape[1] == 1:
            samples = np.repeat(samples, 2, axis=1)

        np.clip(samples, -1.0, 1.0, out=samples)
        return cls(samples, sample_rate)

    @property
    def duration(self) -> float:
        """The length in seconds."""
        return len(self.samples) / self.sample_rate
