"""Regressions for noncanonical keys, and new translations."""

from __future__ import annotations

from string import Formatter
from typing import TYPE_CHECKING

import pytest

from fleasion.config import app_config as app_config_module
from fleasion.gui.conflicts import find_conflicts
from fleasion.localization import get_language, set_language, tr
from fleasion.translations.en import ENGLISH

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> app_config_module.AppConfig:
    monkeypatch.setattr(app_config_module, 'CONFIG_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(app_config_module, 'CONFIGS_FOLDER', tmp_path / 'configs')
    return app_config_module.load_app_config()


@pytest.mark.parametrize(
    ('left', 'right', 'expected'),
    [
        ('TexturePack:00', 'TexturePack:0', False),
        ('TexturePack:00', 'TexturePack', False),
        ('1001:01', 'TexturePack:1', False),
        ('01001:1', 'TexturePack:1', False),
        ('TexturePack:0', 'TexturePack', True),
        ('1001:1', 'TexturePack:1', True),
    ],
)
def test_imported_noncanonical_slot_keys_do_not_create_potential_overlaps(
    config: app_config_module.AppConfig, left: str, right: str, expected: bool
) -> None:
    for name, key in (('a', left), ('b', right)):
        assert config.profiles.create(name)
        config.profiles.set_rules(name, [{'replace_ids': [key], 'with_id': 12345678}])
        config.profiles.set_enabled(name, True)
    found = find_conflicts(config.profiles)
    assert bool(found) is expected
    if expected:
        assert all(conflict.potential for conflict in found)


def _variables(template: str) -> set[str]:
    return {field for _, field, _, _ in Formatter().parse(template) if field is not None}


def test_new_ui_translations_have_matching_placeholders_and_real_localized_strings() -> None:
    from fleasion.translations.de import GERMAN
    from fleasion.translations.es import SPANISH
    from fleasion.translations.fr import FRENCH
    from fleasion.translations.kk import KAZAKH
    from fleasion.translations.pl import POLISH
    from fleasion.translations.pt import PORTUGUESE
    from fleasion.translations.ru import RUSSIAN
    from fleasion.translations.tr import TURKISH
    from fleasion.translations.zh import CHINESE

    prefix_keys = ('ui.gui.command_palette.', 'settings.appearance.glass_', 'ui.gui.conflicts.')
    keys = [key for key in ENGLISH if key.startswith(prefix_keys)]
    keys.extend(('settings.appearance.theme.glass', 'tray.theme.glass'))
    dictionaries = {
        'de': GERMAN, 'es': SPANISH, 'fr': FRENCH, 'kk': KAZAKH,
        'pl': POLISH, 'pt': PORTUGUESE, 'ru': RUSSIAN,
        'tr': TURKISH, 'zh': CHINESE,
    }
    previous = get_language()
    try:
        for language, translations in dictionaries.items():
            assert set(keys) <= translations.keys(), language
            set_language(language)
            for key in keys:
                localized, english = translations[key], ENGLISH[key]
                assert _variables(localized) == _variables(english), (language, key)
                assert localized != english or key.endswith(('.kind_action', '.kind_theme')) and language in {'fr'}, (language, key)
                values = {'value0': 4, 'value1': 2}
                assert tr(key, **values) == localized.format(**values)
    finally:
        set_language(previous)
