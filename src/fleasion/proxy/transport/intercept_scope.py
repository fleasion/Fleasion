"""Which hosts the proxy decrypts, as the current settings decide."""

from __future__ import annotations

from typing import TYPE_CHECKING

from libfleasion.proxy import HostMatcher

from fleasion.proxy.roblox_hosts import INTERCEPT_HOSTS

if TYPE_CHECKING:
    from collections.abc import Iterable


def normalize_host(host: str) -> str:
    """Lowercase *host* and drop surrounding whitespace and a trailing dot."""
    return host.strip().lower().rstrip('.')


class InterceptScope:
    """The hosts decrypted in explicit-proxy mode, changed live from the GUI.

    Fleasion's own feature hosts are always decrypted. Intercept-all widens
    that to every other host, apart from the excluded hosts, which always
    stay undecrypted tunnels.
    """

    def __init__(
        self,
        hosts: Iterable[str] | None = None,
        *,
        all_hosts: bool = False,
        excluded_hosts: Iterable[str] = (),
    ) -> None:
        self.hosts: frozenset[str] = frozenset(hosts) if hosts is not None else INTERCEPT_HOSTS
        """Fleasion's own feature hosts, decrypted whatever the Proxy tab says."""
        self._host_matcher = HostMatcher(list(self.hosts))

        self.all_hosts = all_hosts
        """Whether hosts outside Fleasion's features are decrypted and logged too."""

        self._excluded_hosts = frozenset[str]()
        self._excluded_matcher = HostMatcher([])
        self.excluded_hosts = excluded_hosts

    @property
    def excluded_hosts(self) -> frozenset[str]:
        """Hosts that must stay undecrypted tunnels, normalized."""
        return self._excluded_hosts

    @excluded_hosts.setter
    def excluded_hosts(self, hosts: Iterable[str]) -> None:
        self._excluded_hosts = frozenset(normalize_host(host) for host in hosts if host.strip())
        self._excluded_matcher = HostMatcher(list(self._excluded_hosts))

    def is_excluded(self, host: str) -> bool:
        """Whether *host* must stay an undecrypted tunnel."""
        return self._excluded_matcher.matches(normalize_host(host))

    def should_intercept(self, host: str, port: int) -> bool:
        """Whether an explicit-proxy CONNECT to *host* should be decrypted."""
        host = normalize_host(host)
        return (
            port == 443
            and not self._excluded_matcher.matches(host)
            and (self.all_hosts or self._host_matcher.matches(host))
        )
