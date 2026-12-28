"""Undoing Fleasion's changes to the Roblox files when it exits.

After a verified restart they belong to the replacement, which has already
applied its own by the time the old process exits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.app.single_instance import single_instance_state

if TYPE_CHECKING:
    from fleasion.modifications import ModificationManager


def unlock_modifications(mod_manager: ModificationManager) -> None:
    """Make the managed Roblox files writable again, unless a replacement owns them."""
    if not single_instance_state.handed_over:
        mod_manager.clear_managed_file_read_only()


def restore_modifications(mod_manager: ModificationManager) -> None:
    """Put the original Roblox files back, unless a replacement owns them."""
    if not single_instance_state.handed_over:
        mod_manager.restore_all()
