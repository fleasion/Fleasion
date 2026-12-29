import pytest

from fleasion.utils.roblox import users


class _Response:
    def __init__(self, payload: object, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.ok = status_code < 400

    def json(self) -> object:
        return self._payload

    def raise_for_status(self) -> None:
        assert self.status_code < 400


def _fake(monkeypatch: pytest.MonkeyPatch, pages: dict[str, _Response]) -> None:
    def send(_session: object, url: str, _body: object) -> _Response:
        for part, response in pages.items():
            if part in url:
                return response
        # The plain friends list, which needs no paging
        return _Response({'data': []})

    monkeypatch.setattr(users, '_send', send)


def test_friends_are_paged_and_named(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(
        monkeypatch,
        {
            'cursor=next': _Response({'PageItems': [{'id': 3}], 'NextCursor': None}),
            'friends/find': _Response(
                {'PageItems': [{'id': 2}, {'id': -1}], 'NextCursor': 'next'}
            ),
            '/v1/users': _Response({'data': [{'id': 2, 'name': 'Bo'}, {'id': 3, 'name': 'Al'}]}),
        },
    )
    assert [friend.name for friend in users.fetch_friends('1')] == ['Al', 'Bo']


@pytest.mark.parametrize(
    'find',
    [_Response({}, 403), _Response({'PageItems': [], 'HasMore': False})],
)
def test_private_friends_list_is_reported(
    monkeypatch: pytest.MonkeyPatch, find: _Response
) -> None:
    _fake(monkeypatch, {'friends/find': find, 'friends/count': _Response({'count': 4})})
    with pytest.raises(users.FriendsPrivateError):
        users.fetch_friends('1')


@pytest.mark.parametrize(
    ('text', 'expected'),
    [('Builder_Man', True), ('12345', False), ('two words', False), ('ab', False)],
)
def test_username_detection(text: str, expected: bool) -> None:
    assert users.looks_like_username(text) is expected


def test_signed_out_paging_keeps_the_public_list(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(
        monkeypatch,
        {
            'friends/find': _Response({}, 401),
            '/friends': _Response({'data': [{'id': 2}]}),
            '/v1/users': _Response({'data': [{'id': 2, 'name': 'Bo'}]}),
        },
    )
    assert [friend.name for friend in users.fetch_friends('1')] == ['Bo']
