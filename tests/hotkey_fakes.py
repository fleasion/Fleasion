from __future__ import annotations

from dataclasses import dataclass


@dataclass
class HotkeyProxy:
    refresh_calls: int = 0

    def refresh_custom_fflag_interception(self) -> None:
        self.refresh_calls += 1
