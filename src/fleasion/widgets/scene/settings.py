"""The display options a scene remembers, kept apart so importing it stays cheap."""

from __future__ import annotations

from typing import Protocol


class SceneSettings(Protocol):
    """The display options a scene remembers between previews."""

    @property
    def obj_show_grid(self) -> bool: ...
    @obj_show_grid.setter
    def obj_show_grid(self, value: bool) -> None: ...

    @property
    def obj_show_wireframe(self) -> bool: ...
    @obj_show_wireframe.setter
    def obj_show_wireframe(self, value: bool) -> None: ...
