"""Hiding who the user is in text they are about to share."""

from __future__ import annotations

import getpass
import os
import re
from pathlib import Path
from typing import Final
from urllib.parse import quote

from .paths import LOCAL_APPDATA, USER_HOME

_PLACEHOLDER: Final = 'User'


def _user_names() -> set[str]:
    """Every name the user's own folders can go by."""
    names = {USER_HOME.name}
    try:
        names.add(getpass.getuser())
    except OSError:
        # No account name to be found, so the home folder's has to do
        pass

    # Windows can shorten the name in the temp folder, as in JOHNSM~1, and an
    # elevated Fleasion can have another account's home folder
    users_folder = USER_HOME.parent
    if users_folder != Path(USER_HOME.anchor):
        for folder in (LOCAL_APPDATA, Path(os.environ.get('TEMP', ''))):
            if folder != users_folder and folder.is_relative_to(users_folder):
                names.add(folder.relative_to(users_folder).parts[0])

    names |= {quote(name) for name in names}
    return names - {''}


def anonymize_paths(text: str) -> str:
    """Replace the user's name with ``User`` wherever a file path has it.

    Only a name right after a path separator counts, so a short name that is
    also an ordinary word is left alone in the rest of the text.
    """
    names = sorted(_user_names(), key=len, reverse=True)
    if not names:
        return text
    pattern = rf'(?<=[\\/])(?:{"|".join(map(re.escape, names))})(?!\w)'
    return re.sub(pattern, _PLACEHOLDER, text, flags=re.IGNORECASE)
