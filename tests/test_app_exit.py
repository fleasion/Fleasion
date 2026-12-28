"""What Fleasion does on the way out, and in which order."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.app import core
from fleasion.app.single_instance import single_instance_state

if TYPE_CHECKING:
    from fleasion.modifications import ModificationManager
    from fleasion.proxy.master import ProxyMaster


class _Exit:
    """Records what the exit does to the proxy, the cache and the Roblox files."""

    def __init__(self, *, index_saved: bool = True) -> None:
        self.steps: list[str] = []
        self.index_saved = index_saved
        self.proxy = cast(
            'ProxyMaster',
            SimpleNamespace(
                stop=lambda: self.steps.append('stop proxy'),
                cache_manager=SimpleNamespace(flush_index=self._flush_index),
            ),
        )
        self.modifications = cast(
            'ModificationManager',
            SimpleNamespace(
                clear_managed_file_read_only=lambda: self.steps.append('unlock files'),
                restore_all=lambda: self.steps.append('restore files'),
            ),
        )

    def _flush_index(self) -> bool:
        self.steps.append('save cache index')
        return self.index_saved


@pytest.mark.parametrize('index_saved', [True, False])
def test_exit_stops_the_proxy_before_it_saves_and_restores(
    monkeypatch: pytest.MonkeyPatch, index_saved: bool
) -> None:
    monkeypatch.setattr(single_instance_state, 'handed_over', False)
    leaving = _Exit(index_saved=index_saved)

    core.restore_system(leaving.proxy, leaving.modifications)

    assert leaving.steps == ['unlock files', 'stop proxy', 'save cache index', 'restore files']


def test_exit_after_a_handover_leaves_the_roblox_files_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(single_instance_state, 'handed_over', True)
    leaving = _Exit()

    core.restore_system(leaving.proxy, leaving.modifications)

    assert leaving.steps == ['stop proxy', 'save cache index']
