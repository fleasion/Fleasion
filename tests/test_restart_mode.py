from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.app import tray
from fleasion.config.types import ProxyMode

if TYPE_CHECKING:
    from fleasion.app.tray import SystemTray


@pytest.mark.parametrize(
    ('platform', 'mode', 'verified'),
    [
        ('linux', ProxyMode.ENV, False),
        ('linux', ProxyMode.HOSTS, True),
        ('win32', ProxyMode.ENV, True),
    ],
)
def test_restart_only_verifies_when_the_proxy_port_allows_it(
    monkeypatch: pytest.MonkeyPatch, platform: str, mode: ProxyMode, verified: bool
) -> None:
    seen: list[object] = []

    def restart(**kwargs: object) -> bool:
        seen.append(kwargs['verify_startup'])
        return False

    monkeypatch.setattr(tray.sys, 'platform', platform)
    monkeypatch.setattr(tray, 'restart_fleasion_normally', restart)
    monkeypatch.setattr(tray, '_app_is_admin', lambda: True)
    fake = SimpleNamespace(
        roblox_monitor=None,
        app_config=SimpleNamespace(
            settings=SimpleNamespace(proxy_mode=mode, proxy_features_enabled=True),
            file=SimpleNamespace(flush=lambda: None),
        ),
    )
    tray.SystemTray.restart_fleasion(cast('SystemTray', fake))
    assert seen == [verified]
