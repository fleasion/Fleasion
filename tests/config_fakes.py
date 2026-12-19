"""Real settings objects for tests, without a settings file or configs folder behind them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasion.config.manager import ConfigManager
from fleasion.config.settings import AppState, Layout, Settings

if TYPE_CHECKING:
    from pydantic import BaseModel

_SECTIONS: tuple[tuple[str, type[BaseModel]], ...] = (
    ('settings', Settings),
    ('layout', Layout),
    ('state', AppState),
)
_UPSTREAM_PREFIXES = {'upstream_http_connect_': 'http_connect', 'upstream_socks5_': 'socks5'}


def is_setting(name: str) -> bool:
    """Whether ``name`` is a value some settings section stores."""
    return any(name in model.model_fields for _, model in _SECTIONS) or any(
        name.startswith(prefix) for prefix in _UPSTREAM_PREFIXES
    )


def config_with(**values: object) -> ConfigManager:
    """A ``ConfigManager`` whose sections hold ``values``, each in the section that owns it.

    Flat ``upstream_*`` keys fill the upstream proxy records, as they do on
    disk. Any other value is set on the manager as an attribute, for tests
    that replace one of its methods.
    """
    sections: dict[str, dict[str, object]] = {name: {} for name, _ in _SECTIONS}
    extras: dict[str, object] = {}
    for name, value in values.items():
        owner = next((section for section, model in _SECTIONS if name in model.model_fields), None)
        if owner is not None:
            sections[owner][name] = value
            continue
        prefix = next((prefix for prefix in _UPSTREAM_PREFIXES if name.startswith(prefix)), None)
        if prefix is not None:
            # Settings gathers these flat keys into its upstream records
            sections['settings'][name] = value
            continue
        extras[name] = value

    config = ConfigManager.__new__(ConfigManager)
    config.settings = Settings.model_validate(sections['settings'])
    config.layout = Layout.model_validate(sections['layout'])
    config.state = AppState.model_validate(sections['state'])
    for name, value in extras.items():
        setattr(config, name, value)
    return config
