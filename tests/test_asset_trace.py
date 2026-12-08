"""Privacy and correlation tests for opt-in asset-delivery diagnostics."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from fleasion.proxy import asset_trace
from fleasion.proxy.asset_trace import AssetTrace

if TYPE_CHECKING:
    import pytest

    from fleasion.config.types import ReplacementMaps


def _capture(monkeypatch: pytest.MonkeyPatch) -> tuple[AssetTrace, list[str]]:
    events: list[str] = []

    def collect(category: str, message: str) -> None:
        assert category == 'AssetTrace'
        events.append(message)

    monkeypatch.setattr(asset_trace.log_buffer, 'log', collect)
    return AssetTrace(enabled=True), events


def _maps() -> ReplacementMaps:
    return ({98765: 22222}, set(), {}, {12345: '/private/replacement.mesh'})


def test_trace_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('FLEASION_ASSET_TRACE', raising=False)
    trace = AssetTrace()
    assert not trace.enabled
    trace.request('assetdelivery.roblox.com', 'GET', '/v1/asset/?id=12345', _maps())
    trace.cdn('fts.rbxcdn.com', '/redacted-hash?auth=secret', 'local')


def test_rule_state_reports_effective_maps_and_changes_only_when_needed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    initial: ReplacementMaps = ({}, {98765, 12345}, {}, {})
    trace.rule_state(initial, ['Default'])
    assert 'rule_state enabled_configs=["Default"] enabled_config_count=1' in events[-1]
    assert 'removals=2' in events[-1]
    assert 'removal_keys_sample=12345,98765' in events[-1]
    assert 'id_replacements=0' in events[-1]
    count = len(events)
    trace.rule_state(initial, ['Default'])
    assert len(events) == count
    # The GUI can enable another config even if the resolved maps stay identical
    trace.rule_state(initial, ['Default', 'Extra'])
    assert len(events) == count + 1
    assert 'enabled_config_count=2' in events[-1]
    # A map rebuild must be observable even when its contents have same cardinality
    updated: ReplacementMaps = ({}, {54321, 12345}, {}, {})
    trace.rule_state(updated, ['Default', 'Extra'])
    assert 'removal_keys_sample=12345,54321' in events[-1]
    assert 'removal_keys_sample=12345,98765' not in events[-1]


def test_rule_state_diagnoses_empty_maps_and_bounds_user_config_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    empty: ReplacementMaps = ({}, set(), {}, {})
    names = ['Default', 'test\nnewline', 'X' * 400, *[f'config-{x}' for x in range(9)]]
    trace.rule_state(empty, names)
    entry = events[-1]
    assert 'enabled_config_count=12' in entry
    assert 'enabled_configs=["Default", "test\\nnewline"' in entry
    assert 'X' * 64 in entry and 'X' * 65 not in entry
    assert 'config-8' not in entry
    assert 'removals=0' in entry and 'removal_keys_sample=none' in entry
    assert '\n' not in entry
    trace.rule_state(empty, names)
    assert len(events) == 2


def test_rule_state_reappears_periodically_after_log_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [120.0]
    monkeypatch.setattr(asset_trace.time, 'monotonic', lambda: clock[0])
    trace, events = _capture(monkeypatch)
    maps: ReplacementMaps = ({}, {98765}, {}, {})
    trace.rule_state(maps, ['Default'])
    assert 'reason=initial' in events[-1]
    clock[0] += 59.0
    trace.rule_state(maps, ['Default'])
    assert len(events) == 2
    clock[0] += 1.1
    trace.rule_state(maps, ['Default'])
    assert len(events) == 3
    assert 'reason=periodic' in events[-1]
    clock[0] += 1.0
    trace.rule_state(({}, {54321}, {}, {}), ['Default'])
    assert 'reason=changed' in events[-1]
    assert 'removal_keys_sample=54321' in events[-1]


def test_removal_sample_is_bounded_and_does_not_log_local_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    targets: ReplacementMaps = (
        {91: 111}, set(range(100, 130)), {7: 'https://private.example/auth=secret'},
        {4: '/Users/private/file'},
    )
    trace.rule_state(targets, ['Default'])
    entry = events[-1]
    assert 'id_replacements=1 removals=30 cdn_replacements=1 local_replacements=1' in entry
    assert 'removal_keys_omitted=18' in entry
    assert len(entry.split('removal_keys_sample=')[1].split(' ')[0].split(',')) == 12
    assert '/Users/private/file' not in entry
    assert 'auth=secret' not in entry


def test_batch_logs_bounded_observed_id_sample_with_zero_rule_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    maps: ReplacementMaps = ({}, {99999}, {}, {})
    original = json.dumps([
        {'assetId': asset_id, 'secret': f'ticket-{asset_id}'}
        for asset_id in range(1_000_000, 1_000_030)
    ]).encode()
    trace.rule_state(maps, ['Default'])
    trace.batch(original, original, maps)
    entry = events[-1]
    assert 'items=30 forwarded_items=30 id_swaps=0 target_count=0 target_ids=none' in entry
    assert 'observed_ids_sample=1000000,1000001,1000002,1000003,1000004,1000005,1000006,1000007' in entry
    assert '1000008' not in entry
    assert 'ticket-' not in entry
    huge_id = '9' * 200
    trace.batch(json.dumps([{'assetId': huge_id}]).encode(), b'[]', maps)
    assert 'observed_ids_sample=none' in events[-1]
    assert huge_id not in events[-1]
    matched = json.dumps([{'assetId': 99999}, {'assetId': 22222}]).encode()
    forwarded = json.dumps([{'assetId': 22222}]).encode()
    trace.batch(matched, forwarded, maps)
    assert 'target_count=1 target_ids=99999' in events[-1]
    assert 'observed_ids_sample=99999,22222' in events[-1]


def test_rule_state_disabled_emits_no_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    trace, events = _capture(monkeypatch)
    trace.enabled = False
    trace.rule_state(({}, {1, 2}, {}, {}), ['Default'])
    assert len(events) == 1


def test_direct_request_reports_unhandled_exact_replacement_without_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    trace.request(
        'assetdelivery.roblox.com',
        'GET',
        '/v1/asset/?id=12345&auth=cookie-secret&ticket=private-secret',
        _maps(),
    )
    assert any('replacement_bypassed=True' in e and 'asset_id=12345' in e for e in events)
    assert all('cookie-secret' not in e and 'private-secret' not in e for e in events)
    trace.request('assetdelivery.roblox.com', 'GET', '/v1/asset/?id=777', _maps())
    assert any('asset_id=777' in e and 'replacement_bypassed=False' in e for e in events)
    trace.request(
        'assetdelivery.roblox.com',
        'GET',
        '/v1/asset/?id=98765',
        _maps(),
        rewritten=True,
    )
    assert 'asset_id_rewritten=True' in events[-1]
    assert 'replacement_bypassed=False' in events[-1]
    removal_maps: ReplacementMaps = ({}, {98765}, {}, {})
    trace.request('assetdelivery.roblox.com', 'GET', '/v1/asset/?id=98765', removal_maps)
    assert 'removal_bypassed=True' in events[-1]
    assert 'exact_replacement=False' in events[-1]


def test_cdn_repeated_fetch_detects_consumed_one_shot_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    trace.cdn('fts.rbxcdn.com', '/known-hash?auth=super-secret', None, method='HEAD')
    assert 'method=HEAD' in events[-1]
    trace.cdn('fts.rbxcdn.com', '/known-hash?auth=super-secret', 'local')
    trace.cdn(
        'fts.rbxcdn.com',
        '/known-hash?auth=changed-secret',
        None,
        has_range=True,
        conditional=True,
    )
    assert 'route=local previously_replaced=False' in events[-2]
    assert 'has_range=True conditional=True' in events[-1]
    assert 'route=upstream previously_replaced=True prior_route=local' in events[-1]
    assert 'super-secret' not in '\n'.join(events)
    assert 'changed-secret' not in '\n'.join(events)
    assert '/known-hash' not in '\n'.join(events)


def test_replacement_history_expires_and_stays_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    clock: list[float] = [100.0]
    monkeypatch.setattr(asset_trace.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(asset_trace, '_RECENT_CDN_LIMIT', 2)
    monkeypatch.setattr(asset_trace, '_RECENT_CDN_TTL_SECONDS', 10)
    trace, events = _capture(monkeypatch)
    for name in ('first', 'second', 'third'):
        trace.cdn('fts.rbxcdn.com', f'/{name}', 'local')
    trace.cdn('fts.rbxcdn.com', '/first', None)
    assert 'previously_replaced=False' in events[-1]
    clock[0] += 11
    trace.cdn('fts.rbxcdn.com', '/second', None)
    assert 'previously_replaced=False' in events[-1]


def test_batch_records_target_ids_and_id_swaps_without_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    original = json.dumps([
        {'assetId': 98765, 'assetTypeId': 4, 'requestId': 'secret-request-id'},
        {'assetId': 12345, 'assetTypeId': 1, 'requestId': 'secret-request-id-2'},
        {'assetId': 54321, 'assetTypeId': 3, 'requestId': 'secret-request-id-3'},
    ]).encode()
    modified = json.dumps([
        {'assetId': 22222, 'assetTypeId': 4},
        {'assetId': 12345, 'assetTypeId': 1},
        {'assetId': 54321, 'assetTypeId': 3},
    ]).encode()
    trace.batch(original, modified, _maps())
    assert 'items=3 forwarded_items=3 id_swaps=1 target_count=2 target_ids=98765,12345' in events[-1]
    assert 'secret-request-id' not in events[-1]
    assert '/private/replacement.mesh' not in events[-1]


def test_trace_records_connection_recovery_without_any_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    trace.splice('fts.rbxcdn.com', 'open')
    trace.splice('fts.rbxcdn.com', 'error', detail='ConnectionResetError')
    trace.splice('fts.rbxcdn.com', 'closed', detail='client_plain_bytes=1500')
    trace.splice('fts.rbxcdn.com', 'open')
    trace.response('fts.rbxcdn.com', '/hash?auth=token-secret', 200, 4096)
    trace.response(
        'assetdelivery.roblox.com',
        '/v1/asset/?id=12345&cookie=secret-cookie',
        302,
        0,
        location=b'https://fts.rbxcdn.com/path-to-mesh?auth=redirect-token-secret',
    )
    assert sum('phase=open' in e for e in events) == 2
    assert 'phase=error ConnectionResetError' in events[2]
    assert 'status=200 body_bytes=4096' in events[-2]
    assert 'redirect_host=fts.rbxcdn.com redirect_path_key=' in events[-1]
    assert 'token-secret' not in '\n'.join(events)
    assert 'secret-cookie' not in '\n'.join(events)
    assert 'path-to-mesh' not in '\n'.join(events)


def test_batch_lists_every_audio_id(monkeypatch: pytest.MonkeyPatch) -> None:
    trace, events = _capture(monkeypatch)
    maps: ReplacementMaps = ({}, set(), {}, {})
    entries: list[dict[str, object]] = [
        {'assetId': asset_id, 'assetType': 'Image'} for asset_id in range(2_000_000, 2_000_010)
    ]
    audio: list[dict[str, object]] = [
        {'assetId': 3_000_001, 'assetType': 'Audio'},
        {'assetId': 3_000_002, 'assetTypeId': 3},
        {'assetId': 3_000_001, 'assetType': 'Audio'},
    ]
    entries += audio
    body = json.dumps(entries).encode()
    trace.batch(body, body, maps)
    assert events[-1].endswith('audio_ids=3000001,3000002')
    trace.batch(json.dumps(entries[:2]).encode(), b'[]', maps)
    assert events[-1].endswith('audio_ids=none')


def test_cdn_marks_downloads_the_session_never_handed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, events = _capture(monkeypatch)
    trace.cdn('fts.rbxcdn.com', '/hash?auth=secret', None)
    trace.cdn(
        'fts.rbxcdn.com', '/hash?auth=secret', None, solicited=False, learned_ids=(287062939,)
    )
    trace.cdn('fts.rbxcdn.com', '/hash?auth=secret', 'cdn', solicited=True)
    requests = [event for event in events if 'cdn_request' in event]
    assert 'solicited' not in requests[0]
    assert requests[1].endswith(' solicited=False learned_ids=287062939')
    assert requests[2].endswith(' solicited=True learned_ids=none')
    assert not any('secret' in event for event in events)
