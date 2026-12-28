"""Writing values into desktop entry files, which have escaping rules unlike a shell's."""

from __future__ import annotations

import re
from typing import Final

_EXEC_RESERVED: Final = frozenset(' \t\n"\'\\><~|&;$*?#()`')
"""Characters an Exec argument may only hold inside double quotes."""


def entry_string(value: str) -> str:
    """Escape a value, as backslashes are read before anything else."""
    return value.replace('\\', '\\\\')


def exec_argument(value: str) -> str:
    """Return one argument of an Exec line, quoted when it has to be."""
    # A lone percent sign starts a field code
    value = value.replace('%', '%%')
    if value and _EXEC_RESERVED.isdisjoint(value):
        return value

    quoted = re.sub(r'(["`$\\])', r'\\\1', value)
    return entry_string(f'"{quoted}"')
