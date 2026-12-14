"""The packages import one way: gui uses widgets, widgets use cache, and cache shows nothing itself."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).resolve().parents[1] / 'src' / 'fleasion'

_RULES = {
    'cache': (
        'PySide6.QtWidgets',
        'PySide6.QtGui',
        'PySide6.QtOpenGL',
        'fleasion.widgets',
        'fleasion.gui',
        'fleasion.app',
    ),
    'widgets': (
        'fleasion.gui',
        'fleasion.app',
        'fleasion.cache.cache_manager',
    ),
}
"""The modules each package may never import, as package or module names."""


def _imports(path: Path) -> list[tuple[int, str]]:
    """Every module a file imports, lazily, at run time or for type checking, with its line."""
    tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.lineno, node.module))
            found.extend((node.lineno, f'{node.module}.{alias.name}') for alias in node.names)
    return found


def _banned(module: str, banned: tuple[str, ...]) -> bool:
    return any(module == name or module.startswith(f'{name}.') for name in banned)


@pytest.mark.parametrize('package', sorted(_RULES))
def test_package_imports_only_downward(package: str) -> None:
    banned = _RULES[package]
    offenders = [
        f'{path.relative_to(_PACKAGE)}:{line} imports {module}'
        for path in sorted((_PACKAGE / package).rglob('*.py'))
        for line, module in _imports(path)
        if _banned(module, banned)
    ]
    assert not offenders, '\n'.join(offenders)
