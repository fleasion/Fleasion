"""V3 batches name the TexturePack map they ask for, so rules never have to guess it."""

from __future__ import annotations

import base64
import json

import pytest

from fleasion.proxy.addons.texture_stripper import TextureStripper, textures
from fleasion.proxy.assets.texpack_slots import request_slot_map
from fleasion.proxy.assets.v3_batch import decode_v3_request
from tests.proxy_fakes import StaticReplacements

_PACK = 88088208586015
_NORMAL, _ORM = 1, 2


def _entry(request_id: str, slot: int) -> dict[str, object]:
    fidelity = base64.b64encode(bytes((slot << 5, 0x40))).decode()
    return {
        'requestId': request_id,
        'asset': {'assetId': _PACK},
        'assetType': 'TexturePack',
        'representation': {
            'priorityList': [
                {'format': 'ktx2', 'majorVersion': '8', 'fidelity': fidelity},
                {'format': 'ktx2', 'majorVersion': '6', 'fidelity': 'AEA='},
            ]
        },
    }


def _flattened(*entries: dict[str, object]) -> bytes:
    decoded = decode_v3_request(json.dumps({'assets': entries}).encode())
    assert decoded is not None
    return decoded[0]


@pytest.mark.parametrize(
    ('slots', 'expected'),
    [
        ((_NORMAL, _ORM), {0: _NORMAL, 1: _ORM}),
        ((_ORM, _NORMAL, 0), {0: _ORM, 1: _NORMAL, 2: 0}),
        ((_ORM, _ORM), {0: _ORM, 1: _ORM}),
        ((_NORMAL,), {0: _NORMAL}),
    ],
)
def test_the_requested_representation_names_the_slot(
    slots: tuple[int, ...], expected: dict[int, int]
) -> None:
    body = _flattened(*(_entry(str(index), slot) for index, slot in enumerate(slots)))
    assert request_slot_map(json.loads(body)) == expected


@pytest.mark.parametrize('representation', [None, {}, {'priorityList': []}, {'priorityList': 'x'}])
def test_entries_without_a_usable_representation_keep_their_order(representation: object) -> None:
    entries = [{**_entry(str(index), _ORM), 'representation': representation} for index in range(2)]
    assert request_slot_map(json.loads(_flattened(*entries))) == {0: 0, 1: 1}


def test_a_slot_rule_only_reaches_its_own_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    def as_is(local_path: str, map_index: int | None = None) -> str:
        del map_index
        return local_path

    monkeypatch.setattr(textures, 'convert_texpack_local', as_is)
    stripper = TextureStripper(
        StaticReplacements(({}, set(), {}, {f'{_PACK}:{_NORMAL}': 'normal.png'}))
    )
    body = _flattened(_entry('normal', _NORMAL), _entry('orm', _ORM))
    stripper.process_batch_request(body, {}, 'batch')
    assert stripper.routes.pending == {'batch_normal': ('local', 'normal.png')}
