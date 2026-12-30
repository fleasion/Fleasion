"""Stands in for the proxy behind the Proxy tab."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.proxy.inspection.traffic import TrafficInspector

if TYPE_CHECKING:
    from fleasion.proxy.types import AutoReplaceRule


class FakeProxy:
    """Stands in for ``ProxyMaster``, keeping what a replay would send."""

    def __init__(self) -> None:
        self.inspector = TrafficInspector()
        self.rules: list[AutoReplaceRule] = []
        self.sent: list[tuple[int, bytes]] = []
        self.is_running = True

    def get_auto_replace_rules(self) -> list[AutoReplaceRule]:
        return self.rules

    def set_auto_replace_rules(self, rules: list[AutoReplaceRule]) -> None:
        self.rules = rules

    @staticmethod
    def get_env_proxy_intercept_match() -> str:
        return ''

    @staticmethod
    def get_env_proxy_intercept_all() -> bool:
        return False

    def replay_env_proxy_request(self, entry_id: int) -> bool:
        entry = self.inspector.find(entry_id)
        if entry is None or not self.is_running:
            return False
        self.sent.append((entry_id, bytes(entry['request_raw'] or b'')))
        return True
