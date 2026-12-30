from __future__ import annotations

import json

import pytest

from fleasion.proxy.inspection.auto_replace import apply_body_rule
from fleasion.proxy.flow import FlowResponse
from fleasion.proxy.types import AutoReplaceType


def test_json_path_replacement_preserves_nested_values_and_types() -> None:
    body = b'{"items": [{"id": 4, "values": [true, null, {"name": "asset"}]}]}'
    result = apply_body_rule(
        AutoReplaceType.JSON_PATH, 'items[0].id', '42', body, regex_timeout=1.0
    )
    assert result is not None
    assert json.loads(result) == {'items': [{'id': 42, 'values': [True, None, {'name': 'asset'}]}]}


def test_flow_response_json_accepts_deep_decoded_values_and_rejects_invalid_json() -> None:
    body = b'[' * 600 + b'0' + b']' * 600
    response = FlowResponse(b'HTTP/1.1 200 OK', body)
    value = response.json()
    for _ in range(600):
        assert isinstance(value, list) and len(value) == 1
        value = value[0]
    assert value == 0
    response.content = b'{invalid'
    with pytest.raises(json.JSONDecodeError):
        response.json()
