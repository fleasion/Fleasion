import ast
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from tests.config_fakes import config_with
from fleasion import localization
from fleasion.config import app_config as manager_module
from fleasion.translations.ar import ARABIC
from fleasion.translations.de import GERMAN
from fleasion.translations.es import SPANISH
from fleasion.translations.fil import FILIPINO
from fleasion.translations.fr import FRENCH
from fleasion.translations.it import ITALIAN
from fleasion.translations.ja import JAPANESE
from fleasion.translations.kk import KAZAKH
from fleasion.translations.nl import DUTCH
from fleasion.translations.pl import POLISH
from fleasion.translations.pt import PORTUGUESE
from fleasion.translations.ru import RUSSIAN
from fleasion.translations.sv import SWEDISH
from fleasion.translations.tr import TURKISH
from fleasion.translations.vi import VIETNAMESE
from fleasion.translations.zh import CHINESE


def _register_language(
    monkeypatch: pytest.MonkeyPatch, code: str, table: dict[str, str]
) -> None:
    sources = cast('dict[str, tuple[str, str]]', localization.__dict__['_TRANSLATION_SOURCES'])
    loaded = cast('dict[str, dict[str, str]]', localization.__dict__['_loaded_translations'])
    monkeypatch.setitem(sources, code, ('en', 'ENGLISH'))
    monkeypatch.setitem(loaded, code, table)


def _settings_language_change(settings_module: object, tab: object) -> None:
    settings_tab_class = getattr(settings_module, 'SettingsTab')
    callback = cast(
        'Callable[[object], None]',
        settings_tab_class.__dict__['_on_language_changed'],
    )
    callback(tab)


_TRANSLATED_CATALOGS = {
    'ja': JAPANESE,
    'ar': ARABIC,
    'es': SPANISH,
    'pt': PORTUGUESE,
    'ru': RUSSIAN,
    'kk': KAZAKH,
    'tr': TURKISH,
    'de': GERMAN,
    'nl': DUTCH,
    'fr': FRENCH,
    'fil': FILIPINO,
    'zh': CHINESE,
    'pl': POLISH,
    'vi': VIETNAMESE,
    'it': ITALIAN,
    'sv': SWEDISH,
}


def test_english_is_default_and_supported_languages_are_available() -> None:
    assert localization.available_languages() == (
        ('en', 'English'),
        ('ja', '日本語'),
        ('ar', 'العربية'),
        ('es', 'Español'),
        ('pt', 'Português (Brasil)'),
        ('ru', 'Русский'),
        ('kk', 'Қазақша'),
        ('tr', 'Türkçe'),
        ('de', 'Deutsch'),
        ('nl', 'Nederlands'),
        ('fr', 'Français'),
        ('fil', 'Filipino'),
        ('zh', '简体中文'),
        ('pl', 'Polski'),
        ('vi', 'Tiếng Việt'),
        ('it', 'Italiano'),
        ('sv', 'Svenska'),
    )
    assert localization.normalize_language(None) == 'en'
    assert localization.normalize_language('en-US') == 'en'
    assert localization.normalize_language('ja') == 'ja'
    assert localization.normalize_language('ja-JP') == 'ja'
    assert localization.normalize_language('ar') == 'ar'
    assert localization.normalize_language('ar-SA') == 'ar'
    assert localization.normalize_language('ar_EG') == 'ar'
    assert localization.normalize_language('es-MX') == 'es'
    assert localization.normalize_language('es_ES') == 'es'
    assert localization.normalize_language('pt') == 'pt'
    assert localization.normalize_language('pt-BR') == 'pt'
    assert localization.normalize_language('pt_PT') == 'en'
    assert localization.normalize_language('ru-RU') == 'ru'
    assert localization.normalize_language('kk-KZ') == 'kk'
    assert localization.normalize_language('tr-TR') == 'tr'
    assert localization.normalize_language('de-DE') == 'de'
    assert localization.normalize_language('nl-NL') == 'nl'
    assert localization.normalize_language('nl_BE') == 'nl'
    assert localization.normalize_language('fr-FR') == 'fr'
    assert localization.normalize_language('fil-PH') == 'fil'
    assert localization.normalize_language('tl-PH') == 'fil'
    assert localization.normalize_language('pl-PL') == 'pl'
    assert localization.normalize_language('vi') == 'vi'
    assert localization.normalize_language('vi-VN') == 'vi'
    assert localization.normalize_language('vi_VN') == 'vi'
    assert localization.normalize_language('it-IT') == 'it'
    assert localization.normalize_language('it_CH') == 'it'
    assert localization.normalize_language('sv-SE') == 'sv'
    assert localization.normalize_language('sv_FI') == 'sv'
    assert localization.normalize_language('zh-CN') == 'zh'
    assert localization.normalize_language('zh_Hans') == 'zh'
    assert localization.normalize_language('zh-TW') == 'en'
    assert localization.normalize_language('not-a-language') == 'en'


def test_translation_lookup_formats_and_falls_back_to_english() -> None:
    localization.set_language('not-a-language')
    assert localization.get_language() == 'en'
    assert localization.tr('language.picker.title') == 'Choose Language'
    assert localization.tr('onboarding.step', step=1, total=4) == 'Step 1 of 4'
    assert localization.tr('missing.identifier') == 'missing.identifier'
    assert localization.tr_count(1, 'count.asset.one', 'count.asset.other') == '1 asset'
    assert localization.tr_count(3, 'count.asset.one', 'count.asset.other') == '3 assets'


def test_translation_lookup_formats_and_counts_in_every_language() -> None:
    for code, catalog in _TRANSLATED_CATALOGS.items():
        localization.set_language(code)
        try:
            assert localization.get_language() == code
            assert localization.tr('language.picker.title') == catalog['language.picker.title']
            assert localization.tr('onboarding.step', step=1, total=4) == catalog[
                'onboarding.step'
            ].format(step=1, total=4)
            assert localization.tr_count(1, 'count.asset.one', 'count.asset.other') == catalog[
                'count.asset.one'
            ].format(count=1)
            assert localization.tr_count(3, 'count.asset.one', 'count.asset.other') == catalog[
                'count.asset.other'
            ].format(count=3)
        finally:
            localization.set_language('en')


def test_right_to_left_language_mirrors_qt_layout() -> None:
    """A right-to-left language mirrors new windows without changing an LTR session for good."""
    previous_language = localization.get_language()
    instance = QApplication.instance()
    app = instance if isinstance(instance, QApplication) else QApplication([])
    previous_direction = app.layoutDirection()
    try:
        localization.set_language('ar')
        assert localization.is_right_to_left()
        localization.apply_language_direction(app)
        assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
        window = QWidget()
        assert window.layoutDirection() == Qt.LayoutDirection.RightToLeft
        window.close()

        localization.set_language('en')
        localization.apply_language_direction(app)
        assert not localization.is_right_to_left()
        assert app.layoutDirection() == Qt.LayoutDirection.LeftToRight
    finally:
        localization.set_language(previous_language)
        app.setLayoutDirection(previous_direction)


def test_profile_error_actions_are_localized() -> None:
    localization.set_language('es')
    try:
        action = localization.tr('ui.gui.modifications_tab.profile_action_save')
        assert (
            localization.tr('ui.gui.modifications_tab.could_not_value_profile', value0=action)
            == 'No se pudo guardar el perfil'
        )
    finally:
        localization.set_language('en')


def test_translation_catalogs_match_english_keys_markup_and_placeholders() -> None:
    placeholder_re = re.compile(r'\{[^{}]+\}')
    tag_re = re.compile(r'<[^>]+>')

    for catalog in (
        JAPANESE,
        ARABIC,
        SPANISH,
        PORTUGUESE,
        RUSSIAN,
        KAZAKH,
        TURKISH,
        GERMAN,
        DUTCH,
        FRENCH,
        FILIPINO,
        CHINESE,
        POLISH,
        VIETNAMESE,
        ITALIAN,
        SWEDISH,
    ):
        assert list(catalog) == list(localization.ENGLISH)
        assert len(catalog) == len(localization.ENGLISH)

        for identifier, english in localization.ENGLISH.items():
            translated = catalog[identifier]
            assert isinstance(translated, str), identifier
            assert translated, identifier
            assert sorted(placeholder_re.findall(translated)) == sorted(
                placeholder_re.findall(english)
            ), identifier
            assert tag_re.findall(translated) == tag_re.findall(english), identifier
            assert translated.count('\n') == english.count('\n'), identifier
            assert 'ZXQ' not in translated, identifier


def test_translated_onboarding_uses_the_actual_ui_labels() -> None:
    """The guide fills in control names at runtime, so each step must keep its slots."""
    slots = {
        'onboarding.guide.find': ('{replacer}', '{games}'),
        'onboarding.guide.replace': ('{add}', '{default}'),
        'onboarding.guide.clear': ('{cache}',),
    }
    for code, catalog in _TRANSLATED_CATALOGS.items():
        for identifier, names in slots.items():
            for name in names:
                assert name in catalog[identifier], (code, identifier, name)


def test_translated_open_directory_help_matches_the_button_label() -> None:
    for code, catalog in _TRANSLATED_CATALOGS.items():
        label = catalog['app.click_here_to_open_directory']
        assert catalog['ui.app.click_here_to_open_directory'] == label, code
        for identifier in (
            'app.most_likely_causes_br_a_antivirus_security',
            'ui.app.most_likely_causes_br_a_antivirus_security',
        ):
            assert label in catalog[identifier], (code, identifier, label)


def test_translation_values_include_future_registered_languages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pseudo = dict(localization.ENGLISH)
    pseudo['replacer.action.remove'] = 'Supprimer'
    _register_language(monkeypatch, 'fr-test', pseudo)

    values = localization.translation_values('replacer.action.remove')

    assert 'Remove' in values
    assert 'Eliminar' in values
    assert PORTUGUESE['replacer.action.remove'] in values
    assert 'Supprimer' in values


def test_count_translation_uses_selected_language_without_english_noun_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pseudo = dict(localization.ENGLISH)
    pseudo['count.asset.one'] = '⟦asset-one⟧ {count}'
    pseudo['count.asset.other'] = '⟦asset-many⟧ {count}'
    _register_language(monkeypatch, 'zz', pseudo)
    try:
        localization.set_language('zz')
        assert localization.tr_count(2, 'count.asset.one', 'count.asset.other') == '⟦asset-many⟧ 2'
    finally:
        localization.set_language('en')


def _identifier_tables(tree: ast.Module) -> dict[str, list[str]]:
    """The values of each module-level dict that maps something to string constants, by its name."""
    tables: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        if not isinstance(node.value, ast.Dict):
            continue
        values = [value.value for value in node.value.values if isinstance(value, ast.Constant)]
        strings = [value for value in values if isinstance(value, str)]
        if len(strings) == len(node.value.values):
            tables[node.target.id] = strings
    return tables


def _translation_keys_from_expression(
    node: ast.expr, tables: dict[str, list[str]]
) -> list[str] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        body = _translation_keys_from_expression(node.body, tables)
        orelse = _translation_keys_from_expression(node.orelse, tables)
        if body is not None and orelse is not None:
            return body + orelse
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        return tables.get(node.value.id)
    return None


def test_all_translation_identifiers_exist_in_english_table() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    unknown: list[str] = []
    unsupported_dynamic: list[str] = []

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        tables = _identifier_tables(tree)
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {'tr', 'tr_count'}
                and node.args
            ):
                continue
            if node.func.id == 'tr':
                identifier_expressions = [node.args[0]]
            elif len(node.args) >= 3:
                identifier_expressions = [node.args[1], node.args[2]]
            else:
                unsupported_dynamic.append(
                    f'{path.relative_to(source_root)}:{node.lineno}: malformed tr_count()'
                )
                continue
            location = f'{path.relative_to(source_root)}:{node.lineno}'
            for expression in identifier_expressions:
                keys = _translation_keys_from_expression(expression, tables)
                if keys is None:
                    unsupported_dynamic.append(f'{location}: {ast.unparse(expression)}')
                    continue
                for key in keys:
                    if key not in localization.ENGLISH:
                        unknown.append(f'{location}: {key}')

    assert not unsupported_dynamic, (
        'Translation identifiers must be statically enumerable so coverage can be verified:\n'
        + '\n'.join(unsupported_dynamic)
    )
    assert not unknown, 'Unknown translation identifiers:\n' + '\n'.join(unknown)


def test_common_ui_surfaces_do_not_use_literal_visible_text() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    text_constructors = {
        'QLabel',
        'QPushButton',
        'QCheckBox',
        'QGroupBox',
        'QAction',
        'QMenu',
        'QRadioButton',
        'QListWidgetItem',
        'QTableWidgetItem',
        'QStandardItem',
        'CollapsibleSection',
        '_RichTextButton',
    }
    text_methods = {
        'setText',
        'setWindowTitle',
        'setToolTip',
        'setStatusTip',
        'setPlaceholderText',
        'setTitle',
        'setInformativeText',
        'setDetailedText',
        'setPrefix',
        'setSuffix',
        'setSpecialValueText',
        'setHeaderLabels',
        'setHorizontalHeaderLabels',
        'setVerticalHeaderLabels',
        'addItem',
        'addItems',
        'addAction',
        'addMenu',
        'addRow',
    }
    allowed_symbols = {'', '↺', '✕', '▼', '▶', '►'}
    untranslated: list[str] = []

    def _literal_nodes(node: ast.expr) -> list[ast.expr]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node]
        if isinstance(node, (ast.List, ast.Tuple)):
            return [
                item
                for item in node.elts
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            ]
        if isinstance(node, ast.JoinedStr):
            return [node]
        return []

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            if isinstance(node.func, ast.Name):
                call_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                call_name = node.func.attr
            else:
                continue
            argument_indices: list[int] = []
            if call_name in text_constructors | text_methods:
                argument_indices.append(0)
            if call_name in {'getText', 'getItem', 'getInt', 'getDouble', 'getMultiLineText'}:
                argument_indices.extend([1, 2])
            if call_name in {
                'getOpenFileName',
                'getSaveFileName',
                'getOpenFileNames',
                'getExistingDirectory',
            }:
                argument_indices.append(1)
                if call_name != 'getExistingDirectory':
                    argument_indices.append(3)
            for arg_index in argument_indices:
                if arg_index >= len(node.args):
                    continue
                for literal in _literal_nodes(node.args[arg_index]):
                    if isinstance(literal, ast.Constant):
                        text = literal.value
                    else:
                        text = ast.unparse(literal)
                    if text in allowed_symbols:
                        continue
                    untranslated.append(
                        f'{path.relative_to(source_root)}:{literal.lineno}: '
                        f'{call_name} arg {arg_index} ({text!r})'
                    )

    assert not untranslated, 'Visible UI text must use tr() identifiers:\n' + '\n'.join(
        untranslated
    )


def test_indirect_ui_text_flows_do_not_use_literal_visible_text() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    ui_forwarding_helpers = {
        '_show_text_preview': {0},
        '_show_export_complete_message': {0, 1},
        '_show_replacer_notification': {0, 1},
        '_show_selected_account_launch_failed': {1},
        'set_ok_label': {0},
    }
    ui_signal_names = {
        'status_message',
        'error',
        'texture_error',
        '_failed',
        '_status_update',
        '_error_ready',
        'load_failed',
    }
    untranslated: list[str] = []

    def _is_literal_text(node: ast.expr) -> bool:
        return isinstance(node, (ast.JoinedStr, ast.BinOp)) or (
            isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(node.value)
        )

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                call_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                call_name = node.func.attr
            else:
                continue

            for arg_index in ui_forwarding_helpers.get(call_name, set()):
                if arg_index < len(node.args) and _is_literal_text(node.args[arg_index]):
                    untranslated.append(
                        f'{path.relative_to(source_root)}:{node.lineno}: '
                        f'{call_name} arg {arg_index}: {ast.unparse(node.args[arg_index])}'
                    )

            if call_name == 'ProxyGate':
                candidate_nodes = [
                    keyword.value for keyword in node.keywords if keyword.arg == 'message'
                ]
                for candidate in candidate_nodes:
                    if _is_literal_text(candidate):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{node.lineno}: '
                            f'ProxyGate message: {ast.unparse(candidate)}'
                        )

            if call_name == 'AddAccountDialog':
                candidate_nodes: list[ast.expr] = []
                if len(node.args) > 1:
                    candidate_nodes.append(node.args[1])
                candidate_nodes.extend(
                    keyword.value for keyword in node.keywords if keyword.arg == 'title'
                )
                for candidate in candidate_nodes:
                    if _is_literal_text(candidate):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{node.lineno}: '
                            f'AddAccountDialog title: {ast.unparse(candidate)}'
                        )

            if call_name in {'_preview_hex', '_preview_rbxm'}:
                for keyword in node.keywords:
                    if keyword.arg in {'reason', 'title_prefix'} and _is_literal_text(
                        keyword.value
                    ):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{node.lineno}: '
                            f'{call_name} {keyword.arg}: {ast.unparse(keyword.value)}'
                        )

            if (
                call_name == 'emit'
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr in ui_signal_names
            ):
                for arg_index, arg in enumerate(node.args):
                    if _is_literal_text(arg):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{node.lineno}: '
                            f'{node.func.value.attr}.emit arg {arg_index}: {ast.unparse(arg)}'
                        )

    assert not untranslated, (
        'Indirect user-visible text must use tr() identifiers before it reaches '
        'UI helpers/signals:\n' + '\n'.join(untranslated)
    )


def test_ui_label_constants_and_helper_returns_are_localized() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    ui_constant_suffixes = (
        '_HEADERS',
        '_LABELS',
        '_OPTIONS',
        '_NOTE',
        '_MESSAGE',
        '_COLUMNS',
        '_COLS',
    )
    ui_helper_suffixes = ('_tooltip', '_message', '_display_name', '_humanize_time')
    untranslated: list[str] = []

    def _contains_literal_text(node: ast.AST | None) -> bool:
        if node is None:
            return False
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return bool(node.value.strip())
        if isinstance(node, ast.JoinedStr):
            return any(
                isinstance(part, ast.Constant)
                and isinstance(part.value, str)
                and bool(part.value.strip())
                for part in node.values
            )
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'tr':
            return False
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return any(_contains_literal_text(item) for item in node.elts)
        if isinstance(node, ast.Dict):
            return any(_contains_literal_text(item) for item in node.values)
        if isinstance(node, ast.IfExp):
            return _contains_literal_text(node.body) or _contains_literal_text(node.orelse)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return _contains_literal_text(node.left) or _contains_literal_text(node.right)
        return False

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        source_text = path.read_text(encoding='utf-8')
        tree = ast.parse(source_text, filename=str(path))
        is_ui_module = 'PySide6' in source_text
        for node in ast.walk(tree):
            if is_ui_module and isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if (
                        isinstance(target, ast.Name)
                        and target.id == target.id.upper()
                        and target.id.endswith(ui_constant_suffixes)
                        and _contains_literal_text(node.value)
                    ):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{node.lineno}: {target.id}'
                        )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.endswith(
                ui_helper_suffixes
            ):
                for child in ast.walk(node):
                    if isinstance(child, ast.Return) and _contains_literal_text(child.value):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{child.lineno}: {node.name} return'
                        )

    assert not untranslated, (
        'UI label constants/helper-returned text must be localized:\n' + '\n'.join(untranslated)
    )


def test_ui_collection_labels_are_localized_before_display() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    text_calls = {
        'QLabel',
        'QPushButton',
        'QCheckBox',
        'QGroupBox',
        'QAction',
        'QMenu',
        'QRadioButton',
        'QListWidgetItem',
        'QTableWidgetItem',
        'QStandardItem',
        'CollapsibleSection',
        '_RichTextButton',
        'addAction',
        'addMenu',
        'addItem',
        'addRow',
        'setText',
        'setWindowTitle',
        'setToolTip',
        'setPlaceholderText',
        'setTitle',
    }
    untranslated: list[str] = []

    def _is_raw_string(node: ast.AST | None) -> bool:
        return (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and bool(node.value.strip())
        )

    def _call_name(node: ast.Call) -> str:
        if isinstance(node.func, ast.Name):
            return node.func.id
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
        return ''

    def _tuple_target_names(target: ast.AST) -> list[str | None]:
        if isinstance(target, (ast.Tuple, ast.List)):
            return [item.id if isinstance(item, ast.Name) else None for item in target.elts]
        if isinstance(target, ast.Name):
            return [target.id]
        return []

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        source_text = path.read_text(encoding='utf-8')
        if 'PySide6' not in source_text:
            continue
        tree = ast.parse(source_text, filename=str(path))

        named_collections: dict[str, ast.AST] = {}
        self_collections: dict[str, ast.AST] = {}
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    named_collections[target.id] = node.value
                    if (
                        target.id.lower().endswith(('_labels', '_titles', '_captions'))
                        and isinstance(node.value, ast.Dict)
                        and any(_is_raw_string(value) for value in node.value.values)
                    ):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{node.lineno}: '
                            f'{target.id} contains literal display labels'
                        )
                elif (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == 'self'
                ):
                    self_collections[target.attr] = node.value

        for loop in (node for node in ast.walk(tree) if isinstance(node, ast.For)):
            target_names = _tuple_target_names(loop.target)
            if not target_names:
                continue

            source: ast.AST | None = loop.iter
            dict_items = False
            if isinstance(loop.iter, ast.Name):
                source = named_collections.get(loop.iter.id)
            elif (
                isinstance(loop.iter, ast.Call)
                and isinstance(loop.iter.func, ast.Attribute)
                and loop.iter.func.attr == 'items'
                and isinstance(loop.iter.func.value, ast.Attribute)
                and isinstance(loop.iter.func.value.value, ast.Name)
                and loop.iter.func.value.value.id == 'self'
            ):
                source = self_collections.get(loop.iter.func.value.attr)
                dict_items = True

            if source is None:
                continue

            displayed_indices: set[int] = set()
            for child in ast.walk(loop):
                if (
                    not isinstance(child, ast.Call)
                    or not child.args
                    or _call_name(child) not in text_calls
                ):
                    continue
                first_arg = child.args[0]
                if isinstance(first_arg, ast.Name) and first_arg.id in target_names:
                    displayed_indices.add(target_names.index(first_arg.id))
            if not displayed_indices:
                continue

            if dict_items and isinstance(source, ast.Dict):
                for index in displayed_indices:
                    candidates = source.keys if index == 0 else source.values if index == 1 else []
                    if any(_is_raw_string(candidate) for candidate in candidates):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{loop.lineno}: '
                            f'literal self-collection item flows into visible text'
                        )
                continue

            if not isinstance(source, (ast.List, ast.Tuple)):
                continue
            for index in displayed_indices:
                for entry in source.elts:
                    if isinstance(entry, (ast.Tuple, ast.List)):
                        if index < len(entry.elts) and _is_raw_string(entry.elts[index]):
                            untranslated.append(
                                f'{path.relative_to(source_root)}:{loop.lineno}: '
                                f'literal collection label flows into visible text'
                            )
                            break
                    elif index == 0 and _is_raw_string(entry):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{loop.lineno}: '
                            f'literal collection label flows into visible text'
                        )
                        break

    assert not untranslated, (
        'Collection-backed visible UI labels must be translated before display:\n'
        + '\n'.join(untranslated)
    )


def test_local_variables_forwarded_to_ui_do_not_hide_literal_text() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    text_calls = {
        'QLabel',
        'QPushButton',
        'QCheckBox',
        'QGroupBox',
        'QAction',
        'QMenu',
        'QRadioButton',
        'QListWidgetItem',
        'QTableWidgetItem',
        'QStandardItem',
        'CollapsibleSection',
        '_RichTextButton',
        'addAction',
        'addMenu',
        'addItem',
        'addRow',
        'setText',
        'setWindowTitle',
        'setToolTip',
        'setPlaceholderText',
        'setTitle',
    }
    untranslated: list[str] = []

    def _call_name(node: ast.Call) -> str:
        if isinstance(node.func, ast.Name):
            return node.func.id
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
        return ''

    def _literal_fragments(node: ast.AST | None) -> list[str]:
        if node is None:
            return []
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'tr':
            return []
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.JoinedStr):
            result: list[str] = []
            for part in node.values:
                result.extend(_literal_fragments(part))
            return result
        if isinstance(node, ast.IfExp):
            return _literal_fragments(node.body) + _literal_fragments(node.orelse)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return _literal_fragments(node.left) + _literal_fragments(node.right)
        return []

    def _is_translatable_literal_expression(node: ast.AST) -> bool:
        fragments = [fragment for fragment in _literal_fragments(node) if fragment.strip()]
        if not fragments:
            return False
        joined = ''.join(fragments).strip()
        if joined.startswith(('http://', 'https://')):
            return False
        return any(char.isalnum() for char in joined)

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        source_text = path.read_text(encoding='utf-8')
        if 'PySide6' not in source_text:
            continue
        tree = ast.parse(source_text, filename=str(path))
        for function in (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ):
            assignments: dict[str, tuple[int, ast.AST]] = {}
            for node in ast.walk(function):
                if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        assignments[target.id] = (node.lineno, node.value)

            for call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
                if not call.args or _call_name(call) not in text_calls:
                    continue
                first_arg = call.args[0]
                if not isinstance(first_arg, ast.Name) or first_arg.id not in assignments:
                    continue
                assigned_line, expression = assignments[first_arg.id]
                if _is_translatable_literal_expression(expression):
                    untranslated.append(
                        f'{path.relative_to(source_root)}:{call.lineno}: '
                        f'{first_arg.id} assigned literal UI text at {assigned_line}'
                    )

    assert not untranslated, (
        'Local variables forwarded into visible UI must not hide literal English text:\n'
        + '\n'.join(untranslated)
    )


def test_nested_ui_defaults_and_overloads_do_not_hide_literal_text() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    untranslated: list[str] = []

    def _human_literals(node: ast.AST | None) -> list[str]:
        if node is None:
            return []
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in {'tr', 'tr_count', 'verbatim'}:
                return []
            if isinstance(node.func, ast.Attribute) and node.func.attr == 'get':
                return _human_literals(node.args[1]) if len(node.args) >= 2 else []
            if isinstance(node.func, ast.Name) and node.func.id == 'getattr':
                return _human_literals(node.args[2]) if len(node.args) >= 3 else []
            return []
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value.strip()
            if text and any(char.isalpha() for char in text):
                return [node.value]
            return []
        if isinstance(node, ast.JoinedStr):
            result: list[str] = []
            for part in node.values:
                result.extend(_human_literals(part))
            return result
        if isinstance(node, ast.IfExp):
            return _human_literals(node.body) + _human_literals(node.orelse)
        if isinstance(node, ast.BoolOp):
            result: list[str] = []
            for value in node.values:
                result.extend(_human_literals(value))
            return result
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            result: list[str] = []
            for value in node.elts:
                result.extend(_human_literals(value))
            return result
        return []

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        source_text = path.read_text(encoding='utf-8')
        if 'PySide6' not in source_text:
            continue
        tree = ast.parse(source_text, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                call_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                call_name = node.func.attr
            else:
                continue

            candidates: list[ast.AST] = []
            if call_name == 'QTreeWidgetItem':
                candidates.extend(node.args)
            elif (
                call_name in {'QListWidgetItem', 'QTableWidgetItem', 'QStandardItem'} and node.args
            ):
                candidates.append(node.args[0])
            if call_name in {'getText', 'getItem', 'getInt', 'getDouble', 'getMultiLineText'}:
                candidates.extend(
                    keyword.value for keyword in node.keywords if keyword.arg == 'text'
                )

            for candidate in candidates:
                literals = _human_literals(candidate)
                if literals:
                    untranslated.append(
                        f'{path.relative_to(source_root)}:{node.lineno}: {call_name}: {literals!r}'
                    )

    assert not untranslated, (
        'Nested/default visible UI text must use translation identifiers or verbatim():\n'
        + '\n'.join(untranslated)
    )


def test_translation_placeholders_do_not_inject_literal_human_text() -> None:
    source_root = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'
    untranslated: list[str] = []

    def _contains_human_literal(node: ast.AST | None) -> bool:
        if node is None:
            return False
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in {'tr', 'tr_count', 'verbatim'}:
                return False
            if isinstance(node.func, ast.Name) and node.func.id == 'format_count':
                return True
            if isinstance(node.func, ast.Attribute) and node.func.attr == 'get':
                return len(node.args) >= 2 and _contains_human_literal(node.args[1])
            if isinstance(node.func, ast.Name) and node.func.id == 'getattr':
                return len(node.args) >= 3 and _contains_human_literal(node.args[2])
            return False
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value.strip()
            return bool(
                text
                and any(char.isalpha() for char in text)
                and not text.startswith(('http://', 'https://'))
            )
        if isinstance(node, ast.JoinedStr):
            return any(
                _contains_human_literal(part)
                for part in node.values
                if isinstance(part, ast.Constant)
            )
        if isinstance(node, ast.IfExp):
            return _contains_human_literal(node.body) or _contains_human_literal(node.orelse)
        if isinstance(node, ast.BoolOp):
            return any(_contains_human_literal(value) for value in node.values)
        return False

    for path in source_root.rglob('*.py'):
        if path.name == 'localization.py' or 'translations' in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        scopes: list[ast.AST] = [tree]
        scopes.extend(
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        )
        for scope in scopes:
            stack = list(getattr(scope, 'body', []))
            nodes: list[ast.AST] = []
            while stack:
                current = stack.pop()
                nodes.append(current)
                if (
                    isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                    and current is not scope
                ):
                    continue
                stack.extend(ast.iter_child_nodes(current))

            assignments: dict[str, ast.AST] = {}
            for node in nodes:
                if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        assignments[target.id] = node.value

            for node in nodes:
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == 'tr'
                ):
                    continue
                for keyword in node.keywords:
                    value = keyword.value
                    if isinstance(value, ast.Name) and value.id in assignments:
                        value = assignments[value.id]
                    if _contains_human_literal(value):
                        untranslated.append(
                            f'{path.relative_to(source_root)}:{node.lineno}: '
                            f'{keyword.arg}={ast.unparse(value)}'
                        )

    assert not untranslated, (
        'Translated strings must not receive untranslated human phrases as placeholders; '
        'use tr(), tr_count(), or verbatim() explicitly:\n' + '\n'.join(untranslated)
    )


def test_settings_language_change_is_saved_but_active_language_waits_for_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fleasion.gui import settings_tab as settings_module

    class FakeCombo:
        @staticmethod
        def currentData() -> str:
            return 'de'

    config = config_with(language='en')

    class FakeSettingsTab:
        _language_combo = FakeCombo()
        _config = config

    fake_tab = FakeSettingsTab()
    notices: list[tuple[str, str]] = []
    localization.set_language('en')

    def information(_parent: object, title: str, body: str) -> None:
        notices.append((title, body))

    monkeypatch.setattr(settings_module.QMessageBox, 'information', information)

    _settings_language_change(settings_module, fake_tab)

    assert config.settings.language == 'de'
    assert localization.get_language() == 'en'
    assert notices == [
        (
            localization.tr('settings.language.restart_required_title'),
            localization.tr('settings.language.restart_required_body'),
        )
    ]


def test_config_language_invalid_saved_value_falls_back_to_english(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = tmp_path / 'Fleasion'
    config_dir.mkdir()
    config_file = config_dir / 'settings.json'
    configs_folder = config_dir / 'Configs'
    configs_folder.mkdir()
    config_file.write_text(json.dumps({'language': 'definitely-invalid'}), encoding='utf-8')

    monkeypatch.setattr(manager_module, 'CONFIG_FILE', config_file)
    monkeypatch.setattr(manager_module, 'CONFIGS_FOLDER', configs_folder)

    manager = manager_module.AppConfig.load()
    assert manager.settings.language == 'en'

    manager.settings.language = 'also-invalid'
    assert manager.settings.language == 'en'
    assert json.loads(config_file.read_text(encoding='utf-8'))['language'] == 'en'


def test_fastflag_scan_browser_labels_are_localized_in_every_language() -> None:
    """Guard against English fallback for the user-facing FastFlag browser."""
    keys = (
        'untyped_name_tooltip',
        'name_not_found_tooltip',
        'disable_bootstrapper_flag_management',
        'public_catalog',
        'client_source',
        'choose_exe',
        'client_unavailable',
        'choose_windows_exe',
        'windows_executable_filter',
        'initial_value',
        'windows_scan_failed',
        'installed_scan_failed',
        'type_unknown_label',
        'no_installed_player',
        'reading_installed',
        'select_windows_exe',
        'reading_windows',
        'registered_summary',
        'windows_summary',
        'unverified_fvariables_hint',
        'raw_slot_tooltip',
        'source_generic',
        'source_local',
        'recache',
        'local_fallback',
        'local_scanning',
        'local_failed',
        'local_stale',
        'local_source',
        'local_counts',
        'local_confirmed',
        'local_inferred',
        'local_published_value',
    )
    for code, catalog in _TRANSLATED_CATALOGS.items():
        for suffix in keys:
            identifier = f'modifications.fastflags.{suffix}'
            assert catalog[identifier] != localization.ENGLISH[identifier], (code, identifier)
        for identifier in (
            'ui.gui.settings_tab.roblox_env_proxy',
            'ui.gui.rando_stuff_tab.warning_do_not_share_this_sharing_this',
        ):
            assert catalog[identifier] != localization.ENGLISH[identifier], (code, identifier)
