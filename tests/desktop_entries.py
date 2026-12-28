"""Reading back the desktop entries Fleasion writes, the way a desktop does."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from pathlib import Path

UNUSUAL_FOLDERS: Final = (
    'plain',
    'two words',
    "it's",
    'cash $HOME',
    'tick `id`',
    '100%u',
    'quo"te',
    'back\\slash',
)
"""Folder names with characters that mean something in a desktop entry or a shell."""


def read_entry(path: Path) -> dict[str, str]:
    """Return an entry's values with their string escapes undone."""
    lines = path.read_text(encoding='utf-8').splitlines()
    values = dict(line.split('=', 1) for line in lines if '=' in line)
    return {key: value.replace('\\\\', '\\') for key, value in values.items()}


def split_exec(command: str) -> list[str]:
    """Split an Exec value from read_entry: quotes first, then field codes."""
    words: list[str] = []
    word = ''
    quoted = False
    started = False
    characters = iter(command)
    for character in characters:
        if character == '"':
            quoted = not quoted
            started = True
        elif quoted and character == '\\':
            word += next(characters)
        elif quoted:
            assert character not in '`$', f'{character} must be escaped inside quotes'
            word += character
        elif character == ' ':
            if started:
                words.append(word)
            word, started = '', False
        else:
            assert character not in '\t\n\'\\><~|&;$*?#()`', f'{character} must be quoted'
            word += character
            started = True
    assert not quoted
    if started:
        words.append(word)

    assert all('%' not in word.replace('%%', '') for word in words)
    return [word.replace('%%', '%') for word in words]
