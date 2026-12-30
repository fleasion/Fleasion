"""Writing AppleScript source."""

from __future__ import annotations

import json


def applescript_string(text: str) -> str:
    """Return a string literal, quotes included."""
    # AppleScript shares JSON's quoting, but rejects its \u escapes
    return json.dumps(text, ensure_ascii=False)
