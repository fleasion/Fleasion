from __future__ import annotations

import gzip
import json
import pytest

from fleasion.cache.preview.content import parse_json


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-16', 'utf-16-le', 'utf-16-be'])
@pytest.mark.parametrize('compressed', [False, True])
def test_cache_json_preview_retains_supported_encodings(encoding: str, compressed: bool) -> None:
    value = {'items': [{'name': 'café', 'enabled': True, 'value': None}]}
    data = json.dumps(value, ensure_ascii=False).encode(encoding)
    if compressed:
        data = gzip.compress(data)
    result = parse_json(data)
    assert result == value


def test_cache_json_preview_rejects_invalid_data() -> None:
    assert parse_json(b'{broken') is None
