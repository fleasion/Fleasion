"""Auto Replace on bodies that are not plain text, and on hand-written rules."""

from __future__ import annotations

import asyncio
import re
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from fleasion.proxy.inspection.auto_replace import apply_body_rules, checked_rule
from fleasion.proxy.server import FleasionProxy
from fleasion.proxy.types import AutoReplaceType, Direction
from fleasion.utils import log_buffer
from tests.proxy_fakes import loopback_exchange

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from fleasion.proxy.addons.cache_scraper import CacheScraper
    from fleasion.proxy.addons.texture_stripper import TextureStripper
    from fleasion.proxy.types import AutoReplaceRule

_HOST = 'apis.roblox.com'
_SLOW = r'(a|aa)+$'
_SLOW_BODY = b'a' * 60 + b'!'
_BINARY = b'\x89PNG\r\n\x1a\n' + bytes(range(256)) + b'name=old\xff'


def _regex(match: str, replacement: str) -> list[AutoReplaceRule]:
    return [{'type': AutoReplaceType.REGEX, 'match': match, 'replacement': replacement}]


def test_regex_without_a_match_leaves_binary_bodies_alone() -> None:
    rules = _regex('absent', 'x')
    assert apply_body_rules(rules, Direction.RESPONSE, _HOST, '/', _BINARY) == (_BINARY, False)


def test_regex_match_changes_only_the_matched_text() -> None:
    body, changed = apply_body_rules(
        _regex(r'name=(\w)ld', r'name=\1ne'), Direction.RESPONSE, _HOST, '/', _BINARY
    )
    assert changed
    assert body == _BINARY.replace(b'name=old', b'name=one')


def test_regex_still_matches_text_outside_ascii() -> None:
    body, changed = apply_body_rules(
        _regex('caf.', 'th\xe9'), Direction.RESPONSE, _HOST, '/', 'caf\xe9'.encode()
    )
    assert (body, changed) == ('th\xe9'.encode(), True)


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []

    def log(_category: str, message: str) -> None:
        messages.append(message)

    monkeypatch.setattr(log_buffer, 'log', log)
    return messages


def test_slow_regex_rules_share_one_time_limit_and_are_logged_once(logged: list[str]) -> None:
    slow = [rule for index in range(8) for rule in _regex(f'{_SLOW}|never{index}', 'x')]
    rules = [*slow, *_regex('!', '?')]

    for _ in range(2):
        started = time.monotonic()
        result = apply_body_rules(rules, Direction.RESPONSE, _HOST, '/', _SLOW_BODY)

        # One limit takes a second, and eight of them take well over three
        assert time.monotonic() - started < 3

        # The slow rules leave the body alone, and the last one still runs
        assert result == (_SLOW_BODY.replace(b'!', b'?'), True)

    assert len(logged) == len(slow)


@pytest.mark.parametrize(
    ('match', 'replacement', 'body', 'expected'),
    [
        (r'(?P<key>id)=(\d+)', r'\2=\g<key>\g<0>', 'id=12', '12=idid=12'),
        (r'(?i)NAME', 'x', 'a name', 'a x'),
        (r'(?ms)^b.c$', 'x', 'a\nb\nc\nd', 'a\nx\nd'),
        ('x*', '-', 'abxd', '-a-b--d-'),
        (r'(a)|b', r'[\1]', 'ab', '[a][]'),
        ('a{2}', 'x', 'aaa', 'xa'),
        # Braces that are not a repeat are plain text
        ('/users/{s}/', 'x', '/users/{s}/', 'x'),
        ('{e}', 'x', 'a{e}b', 'axb'),
        (r'a\{e<=1}', 'x', 'a{e<=1}b', 'xb'),
        ('[{]i{1}', 'x', '{i', 'x'),
        (r'\N{BULLET}', 'x', '\u2022', 'x'),
    ],
)
def test_regex_rules_follow_python_syntax(
    match: str, replacement: str, body: str, expected: str
) -> None:
    result = apply_body_rules(
        _regex(match, replacement), Direction.RESPONSE, _HOST, '/', body.encode()
    )
    assert result == (expected.encode(), True)


@pytest.mark.parametrize(
    ('match', 'replacement'),
    [('(', 'x'), (r'\p{L}', 'x'), ('b(?i)a', 'x'), ('a', r'\2'), ('a', r'\q'), ('a', r'\g<n>')],
)
def test_invalid_regex_rules_are_reported_in_python_terms(
    match: str, replacement: str, logged: list[str]
) -> None:
    with pytest.raises((re.error, IndexError)) as error:
        re.sub(match, replacement, 'ba')

    result = apply_body_rules(
        _regex(match, replacement), Direction.RESPONSE, _HOST, '/', b'ba'
    )

    assert result == (b'ba', False)
    assert logged == [f'Rule {match!r} -> {replacement!r} failed: {error.value}']


@pytest.mark.usefixtures('logged')
def test_a_slow_regex_rule_does_not_hold_up_other_traffic() -> None:
    gaps: list[float] = []

    async def other_traffic() -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.005)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    response = f'HTTP/1.1 200 OK\r\nContent-Length: {len(_SLOW_BODY)}\r\n\r\n'.encode()
    received = _exchange(_regex(_SLOW, 'x'), response + _SLOW_BODY, meanwhile=other_traffic)

    assert received.endswith(b'\r\n\r\n' + _SLOW_BODY)
    assert max(gaps) < 0.25


def _exchange(
    rules: list[AutoReplaceRule],
    response: bytes,
    meanwhile: Callable[[], Coroutine[object, object, None]] | None = None,
    method: str = 'GET',
) -> bytes:
    """Send one request through a real session and return what the client receives."""

    async def run() -> bytes:
        other = asyncio.create_task(meanwhile()) if meanwhile is not None else None
        proxy = FleasionProxy(
            texture_stripper=cast('TextureStripper', SimpleNamespace()),
            cache_scraper=cast('CacheScraper', SimpleNamespace(enabled=False)),
            host_certs={},
            tls_splice=True,
            intercept_hosts={_HOST},
            auto_replace_rules=rules,
        )
        request = f'{method} / HTTP/1.1\r\nHost: {_HOST}\r\nConnection: close\r\n\r\n'
        received = await loopback_exchange(proxy, _HOST, request.encode(), response)
        if other is not None:
            other.cancel()
        return received

    return asyncio.run(run())


@pytest.mark.parametrize('encoding', [b'br', b'gzip'])
def test_a_header_rule_keeps_the_label_of_a_body_it_could_not_decode(encoding: bytes) -> None:
    body = b'\x0b\x02\x80compressed\xff\x03'
    response = (
        b'HTTP/1.1 200 OK\r\nContent-Encoding: ' + encoding + b'\r\n'
        b'Content-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body
    )
    rules: list[AutoReplaceRule] = [
        {'type': AutoReplaceType.HEADER, 'match': 'x-added', 'replacement': 'yes'}
    ]
    head, _, received = _exchange(rules, response).partition(b'\r\n\r\n')

    assert received == body
    assert b'x-added: yes' in head
    assert b'content-encoding: ' + encoding in head


@pytest.mark.parametrize(
    ('method', 'head'),
    [
        ('HEAD', b'HTTP/1.1 200 OK\r\nContent-Length: 1234\r\nETag: "a"\r\n'),
        ('GET', b'HTTP/1.1 304 Not Modified\r\nETag: "a"\r\n'),
        ('DELETE', b'HTTP/1.1 204 No Content\r\nETag: "a"\r\n'),
    ],
)
def test_rules_only_edit_the_headers_of_a_response_without_a_body(method: str, head: bytes) -> None:
    rules: list[AutoReplaceRule] = [
        {'type': AutoReplaceType.HEADER, 'match': 'x-added', 'replacement': 'yes'},
        *_regex('^$', 'a body'),
    ]
    received = _exchange(rules, head + b'\r\n', method=method)

    lines = {line.lower() for line in head.split(b'\r\n') if line}
    edited, _, body = received.partition(b'\r\n\r\n')
    assert {line.lower() for line in edited.split(b'\r\n')} == lines | {b'x-added: yes'}
    assert body == b''


def test_numbers_in_a_rule_become_the_text_the_table_shows() -> None:
    rule = checked_rule({'match': 123, 'replacement': 4.5, 'note': 'ignored', 'enabled': True})
    assert rule == {'match': '123', 'replacement': '4.5', 'enabled': True}
    assert apply_body_rules([rule], Direction.REQUEST, _HOST, '/', b'id=123') == (b'id=4.5', True)


@pytest.mark.parametrize(
    'raw',
    [
        {'match': ['a']},
        {'match': None},
        {'match': True},
        {'enabled': 'yes'},
        {'type': 'xml'},
        {'direction': 'sideways'},
    ],
)
def test_a_rule_that_could_never_apply_is_rejected(raw: dict[str, object]) -> None:
    with pytest.raises((TypeError, ValueError), match=next(iter(raw))):
        checked_rule(raw)
