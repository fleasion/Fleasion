"""What Fleasion 2.5.1 wrote to the settings of Quadra and Nutmeg, which is still cleaned up."""

from __future__ import annotations

import json
import tomllib
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from pathlib import Path

_PROXY_NAMES = (
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'ALL_PROXY',
    'http_proxy',
    'https_proxy',
    'all_proxy',
    'NO_PROXY',
    'no_proxy',
)


def _applied(proxy_url: str, environ: list[str]) -> dict[str, str]:
    bypass = 'localhost,127.0.0.1,::1'
    return {
        **{n: bypass if n.lower() == 'no_proxy' else proxy_url for n in _PROXY_NAMES},
        'ROSEMARY_ENVIRON': '\n'.join((*environ, *_PROXY_NAMES)),
    }


def add_old_nutmeg_variables(proxy_url: str, config: Path, state: Path) -> None:
    """Set the variables and write the recovery record, as arming Env Proxy once did."""
    existed = config.exists()
    document = cast('dict[str, object]', json.loads(config.read_text()) if existed else {})
    extra = cast('dict[str, str]', document.get('extra_env', {}))
    applied = _applied(proxy_url, [value for value in [extra.get('ROSEMARY_ENVIRON')] if value])
    record = {
        'version': 1,
        'config_path': str(config),
        'config_existed': existed,
        'extra_existed': 'extra_env' in document,
        'prior': {name: extra.get(name) for name in applied},
        'applied': applied,
    }
    for path, content in ((state, record), (config, {**document, 'extra_env': extra | applied})):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding='utf-8')


def add_old_quadra_entries(proxy_url: str, config: Path, state: Path) -> None:
    """Append the entries and write the recovery record, as arming Env Proxy once did."""
    text = config.read_text(encoding='utf-8')
    variables = tomllib.loads(text).get('environment_variables')
    entries = cast('list[dict[str, object]]', variables or [])
    environ = [str(entry['value']) for entry in entries if entry['name'] == 'ROSEMARY_ENVIRON']
    applied = _applied(proxy_url, environ[-1:])

    record = {
        'version': 1,
        'settings_path': str(config),
        'prior_length': len(entries),
        'prior_style': 'missing' if variables is None else 'tables' if entries else 'empty_array',
        'prior_matches': {
            name: sum(
                (entry['name'], entry['value'], entry['enabled']) == (name, value, True)
                for entry in entries
            )
            for name, value in applied.items()
        },
        'applied': applied,
    }
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(record), encoding='utf-8')

    text = text.replace('environment_variables = []\n', '')
    for name, value in applied.items():
        text += (
            f'\n[[environment_variables]]\nname = "{name}"\n'
            f'value = {json.dumps(value)}\nenabled = true\n'
        )
    config.write_text(text, encoding='utf-8')
