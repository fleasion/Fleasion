"""Auto Replace: user rules that rewrite bodies, headers and query strings in flight.

Rules run in order, each on the output of the previous one. A rule that
fails, such as a bad regex or a JSON path that does not resolve, is logged
and skipped, so one broken rule never blocks the others or the traffic.
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING, Final, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import regex

from fleasion.proxy.types import AutoReplaceType, Direction, RuleDirection
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from fleasion.proxy.http.message import Headers
    from fleasion.proxy.types import AutoReplaceRule
    from fleasion.utils.formats.json_types import JsonValue

type _JsonPathTarget = tuple[list[JsonValue], int] | tuple[dict[str, JsonValue], str]

_BODY_RULE_TYPES = frozenset(
    {AutoReplaceType.PLAIN, AutoReplaceType.REGEX, AutoReplaceType.JSON_PATH}
)
_JSON_PATH_TOKEN_RE = re.compile(r'[^.\[\]]+|\[\d+\]')
_TEXT_FIELDS = ('match', 'replacement', 'host_filter', 'path_filter')
_CHOICE_FIELDS: Final = {'type': AutoReplaceType, 'direction': RuleDirection}
_BODY_RULE_ERRORS = (
    IndexError,
    KeyError,
    TypeError,
    ValueError,
    re.error,
    regex.error,
    json.JSONDecodeError,
)

_REGEX_SECONDS_PER_MESSAGE: Final = 1.0
"""How long all regex rules together may spend on one message."""

_PLAIN_BRACE: Final = re.compile(r'(\\N\{[^}]*\}|\\.)|\{(?!\d*,?\d*\})', re.DOTALL)
"""A brace that starts no repeat, or an escape to leave alone."""

_slow_rules_logged: set[tuple[str, str]] = set()


#
# Imported rules
#


def checked_rule(raw: Mapping[str, object]) -> AutoReplaceRule:
    """Build a rule from hand-written JSON, refusing one that cannot apply.

    Raises ``TypeError`` for a value of the wrong type and ``ValueError`` for an
    unknown choice, both naming the field. Numbers in text fields become text, since matching always compares text.
    Fields left out stay out, and unknown ones are dropped.
    """
    rule: AutoReplaceRule = {}
    for name in _TEXT_FIELDS:
        value = raw.get(name, '')
        if isinstance(value, bool) or not isinstance(value, str | int | float):
            msg = f'"{name}" must be text, not {json.dumps(value)}'
            raise TypeError(msg)
        if name in raw:
            rule[name] = str(value)

    for name, choices in _CHOICE_FIELDS.items():
        value = raw.get(name)
        if name in raw and value not in list(choices):
            expected = ', '.join(choices)
            msg = f'"{name}" must be one of {expected}, not {json.dumps(value)}'
            raise ValueError(msg)
        if name in raw:
            rule[name] = str(value)

    enabled = raw.get('enabled', True)
    if not isinstance(enabled, bool):
        msg = f'"enabled" must be true or false, not {json.dumps(enabled)}'
        raise TypeError(msg)
    if 'enabled' in raw:
        rule['enabled'] = enabled
    return rule


#
# Rule selection
#


def _filter_matches(value: str, filter_text: str) -> bool:
    """Match a host or path filter, where empty means unrestricted.

    A ``!=needle`` filter applies when the value does not contain the needle.
    Both forms are case-insensitive substring matches.
    """
    filter_text = (filter_text or '').strip()
    if not filter_text:
        return True
    negate = filter_text.startswith('!=')
    needle = (filter_text[2:] if negate else filter_text).strip().lower()
    if not needle:
        return True
    contains = needle in (value or '').lower()
    return not contains if negate else contains


def _rule_type(rule: AutoReplaceRule) -> AutoReplaceType | None:
    """A rule's type, plain text when unset; ``None`` for a type this version does not know."""
    stored = rule.get('type') or AutoReplaceType.PLAIN
    return AutoReplaceType(stored) if stored in AutoReplaceType else None


def _rule_applies(rule: AutoReplaceRule, direction: Direction, host: str, path: str) -> bool:
    if not rule.get('enabled', True):
        return False
    if (rule.get('direction') or RuleDirection.BOTH) not in {RuleDirection.BOTH, direction}:
        return False
    if not _filter_matches(host, rule.get('host_filter', '')):
        return False
    if not _filter_matches(path, rule.get('path_filter', '')):
        return False
    return bool(rule.get('match'))


def _rules_of_type(
    rules: Iterable[AutoReplaceRule],
    rule_type: AutoReplaceType,
    direction: Direction,
    host: str,
    path: str,
) -> list[AutoReplaceRule]:
    return [
        rule
        for rule in rules
        if _rule_type(rule) == rule_type and _rule_applies(rule, direction, host, path)
    ]


#
# JSON paths
#


def _json_path_child(container: JsonValue, token: str) -> JsonValue | None:
    if token.startswith('['):
        index = int(token[1:-1])
        if isinstance(container, list) and index < len(container):
            return container[index]
        return None
    if isinstance(container, dict):
        return container.get(token)
    return None


def _json_path_target(container: JsonValue, token: str) -> _JsonPathTarget | None:
    if token.startswith('['):
        index = int(token[1:-1])
        if isinstance(container, list) and index < len(container):
            return container, index
        return None
    if isinstance(container, dict):
        return container, token
    return None


def _resolve_json_path(data: JsonValue, path_expr: str) -> _JsonPathTarget | None:
    """Walk a dot and bracket path such as ``data[0].id`` to its writable slot."""
    tokens = _JSON_PATH_TOKEN_RE.findall(path_expr)
    if not tokens:
        return None
    container = data
    for token in tokens[:-1]:
        child = _json_path_child(container, token)
        if child is None:
            return None
        container = child
    return _json_path_target(container, tokens[-1])


def _coerce_replacement_value(replacement: str) -> JsonValue:
    """Type a replacement typed as plain text, so a numeric id stays a number."""
    stripped = replacement.strip()
    if re.fullmatch(r'-?\d+', stripped):
        return int(stripped)
    if re.fullmatch(r'-?\d+\.\d+', stripped):
        return float(stripped)
    if stripped.lower() in {'true', 'false'}:
        return stripped.lower() == 'true'
    if stripped.lower() == 'null':
        return None
    return replacement


#
# Regex rules
#


def has_regex_rule(
    rules: Iterable[AutoReplaceRule], direction: Direction, host: str, path: str
) -> bool:
    """Whether a regex rule applies, which can take up to the time limit."""
    return bool(_rules_of_type(rules, AutoReplaceType.REGEX, direction, host, path))


def _regex_replace(match: str, replacement: str, text: str, timeout: float) -> str:
    """Do what ``re.sub`` does, but raise ``TimeoutError`` once *timeout* seconds have passed.

    Other threads keep running during the search.
    """
    # Only Python's own syntax is accepted. A negative count checks the pattern
    # and the replacement without searching
    re.sub(match, replacement, '', count=-1)

    # The regex package reads braces such as {e} as approximate matching
    pattern = _PLAIN_BRACE.sub(lambda found: found[1] or r'\{', match)
    return regex.compile(pattern, regex.VERSION0).sub(replacement, text, timeout=timeout)


def _log_slow_rule(match: str, replacement: str) -> None:
    if (match, replacement) in _slow_rules_logged:
        return
    _slow_rules_logged.add((match, replacement))
    log_buffer.log(
        'AutoReplace',
        f'Rule {match!r} -> {replacement!r} took too long, so it was skipped. '
        'This is only logged once per rule',
    )


#
# Applying rules
#


def apply_body_rule(
    rule_type: AutoReplaceType, match: str, replacement: str, body: bytes, regex_timeout: float
) -> bytes | None:
    """Apply one plain, regex or JSON path rule. None means the JSON path did not resolve."""
    if rule_type is AutoReplaceType.REGEX:
        # Bytes that are not text survive the round trip around the matches
        text = body.decode('utf-8', errors='surrogateescape')
        text = _regex_replace(match, replacement, text, regex_timeout)
        return text.encode('utf-8', errors='surrogateescape')

    if rule_type is AutoReplaceType.JSON_PATH:
        # The JSON decoder creates only JSON-compatible builtins
        data = cast('JsonValue', json.loads(body))
        resolved = _resolve_json_path(data, match)
        if resolved is None:
            return None
        container, key = resolved
        value = _coerce_replacement_value(replacement)
        match container, key:
            case list(), int():
                container[key] = value
            case dict(), str():
                container[key] = value
            case _:
                pass
        return json.dumps(data).encode('utf-8')

    return body.replace(
        match.encode('utf-8', errors='replace'),
        replacement.encode('utf-8', errors='replace'),
    )


def apply_body_rules(
    rules: Iterable[AutoReplaceRule], direction: Direction, host: str, path: str, body: bytes
) -> tuple[bytes, bool]:
    """Run the body rules against a decompressed request or response body.

    Returns
    -------
    tuple[bytes, bool]
        The resulting body and whether any rule changed it.
    """
    if not rules or not body:
        return body, False

    changed = False
    result = body
    regex_seconds_left = _REGEX_SECONDS_PER_MESSAGE
    for rule in rules:
        rule_type = _rule_type(rule)
        if rule_type is None or rule_type not in _BODY_RULE_TYPES:
            continue
        if not _rule_applies(rule, direction, host, path):
            continue

        match = rule.get('match') or ''
        replacement = rule.get('replacement') or ''

        # Half of what is left, so slow rules never use up the time of the next ones
        regex_timeout = regex_seconds_left / 2
        started = time.monotonic()
        try:
            new_result = apply_body_rule(rule_type, match, replacement, result, regex_timeout)
        except TimeoutError:
            _log_slow_rule(match, replacement)
            continue
        except _BODY_RULE_ERRORS as exc:
            log_buffer.log('AutoReplace', f'Rule {match!r} -> {replacement!r} failed: {exc}')
            continue
        finally:
            if rule_type is AutoReplaceType.REGEX:
                regex_seconds_left -= min(time.monotonic() - started, regex_timeout)

        if new_result is not None and new_result != result:
            changed = True
            result = new_result
    return result, changed


def apply_header_rules(
    rules: Iterable[AutoReplaceRule], direction: Direction, host: str, path: str, headers: Headers
) -> tuple[Headers, bool]:
    """Set the header each header rule names, adding it when it is missing."""
    if not rules:
        return headers, False

    changed = False
    result = dict(headers)
    for rule in _rules_of_type(rules, AutoReplaceType.HEADER, direction, host, path):
        name = (rule.get('match') or '').strip().lower().encode('ascii', errors='replace')
        if not name:
            continue
        value = (rule.get('replacement') or '').encode('utf-8', errors='replace')
        if result.get(name) != value:
            result[name] = value
            changed = True
    return result, changed


def apply_query_rules(rules: Iterable[AutoReplaceRule], host: str, path: str) -> tuple[str, bool]:
    """Set the query parameter each rule names in a request path, appending it when missing."""
    if not rules:
        return path, False

    changed = False
    result_path = path
    for rule in rules:
        # Filters see the path as earlier rules left it
        if _rule_type(rule) is not AutoReplaceType.QUERY_PARAM:
            continue
        if not _rule_applies(rule, Direction.REQUEST, host, result_path):
            continue
        name = (rule.get('match') or '').strip()
        if not name:
            continue

        value = rule.get('replacement') or ''
        split = urlsplit(result_path)
        pairs = parse_qsl(split.query, keep_blank_values=True)
        new_pairs = [(key, value if key == name else old) for key, old in pairs]
        if not any(key == name for key, _ in pairs):
            new_pairs.append((name, value))

        if new_pairs != pairs:
            result_path = urlunsplit(('', '', split.path, urlencode(new_pairs), split.fragment))
            changed = True
    return result_path, changed
