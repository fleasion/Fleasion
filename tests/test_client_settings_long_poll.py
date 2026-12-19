"""Deterministic bounded long-poll tests for unchanged ClientSettings responses."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from fleasion.config.settings import CUSTOM_FFLAG_FIELDS
from fleasion.proxy.client_settings.long_poll import (
    CLIENT_SETTINGS_MAX_HOLD_SECONDS,
    ClientSettingsHoldOutcome,
    wait_for_client_settings_change,
)


def test_hold_has_exact_bounded_timeout_and_validates_parameters() -> None:
    assert CLIENT_SETTINGS_MAX_HOLD_SECONDS == 4.5

    async def run() -> None:
        flags = (('FFlagExample', 'A'),)
        loop = asyncio.get_running_loop()
        before = loop.time()
        result = await wait_for_client_settings_change(
            flags,
            0,
            lambda: flags,
            lambda: 0,
            lambda: False,
            max_hold_seconds=0.025,
            poll_seconds=0.005,
        )
        elapsed = loop.time() - before
        assert result == ClientSettingsHoldOutcome.EXPIRED
        assert 0.02 <= elapsed < 0.15
        with pytest.raises(ValueError, match='safety margin'):
            await wait_for_client_settings_change(
                flags, 0, lambda: flags, lambda: 0, lambda: False,
                max_hold_seconds=5,
            )
        with pytest.raises(ValueError, match='positive'):
            await wait_for_client_settings_change(
                flags, 0, lambda: flags, lambda: 0, lambda: False,
                poll_seconds=0,
            )

    asyncio.run(run())


def test_hold_wakes_when_configuration_changes() -> None:
    async def run() -> None:
        state = {'signature': (('FFlagExample', 'A'),)}
        loop = asyncio.get_running_loop()
        loop.call_later(0.015, state.__setitem__, 'signature', (('FFlagExample', 'B'),))
        before = loop.time()
        result = await wait_for_client_settings_change(
            (('FFlagExample', 'A'),),
            0,
            lambda: state['signature'],
            lambda: 0,
            lambda: False,
            max_hold_seconds=0.2,
            poll_seconds=0.005,
        )
        assert result == ClientSettingsHoldOutcome.CHANGED
        assert loop.time() - before < 0.1

    asyncio.run(run())


@pytest.mark.parametrize(
    ('state_name', 'expected'),
    [
        ('closed', ClientSettingsHoldOutcome.DISCONNECTED),
        ('generation', ClientSettingsHoldOutcome.RESTARTED),
    ],
)
def test_hold_aborts_on_disconnect_or_new_player(
    state_name: str, expected: ClientSettingsHoldOutcome
) -> None:
    async def run() -> None:
        state = {'closed': False, 'generation': 0}
        loop = asyncio.get_running_loop()
        loop.call_later(0.015, state.__setitem__, state_name, 1)
        result = await wait_for_client_settings_change(
            (), 0, lambda: (), lambda: int(state['generation']),
            lambda: bool(state['closed']), max_hold_seconds=0.2, poll_seconds=0.005,
        )
        assert result == expected

    asyncio.run(run())


def test_hold_can_be_cancelled_while_pending() -> None:
    async def run() -> None:
        task = asyncio.create_task(wait_for_client_settings_change(
            (), 0, lambda: (), lambda: 0, lambda: False,
            max_hold_seconds=4.5,
        ))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_pushed_event_wakes_all_waiters_without_periodic_state_checks() -> None:
    from fleasion.proxy.client_settings.long_poll import ClientSettingsChangeSignal

    async def run() -> None:
        signal = ClientSettingsChangeSignal()
        state: list[tuple[tuple[str, str], ...]] = [(('FFlagExample', 'A'),)]
        reads = [0]

        def flags() -> tuple[tuple[str, str], ...]:
            reads[0] += 1
            return state[0]

        async def wait() -> ClientSettingsHoldOutcome:
            return await wait_for_client_settings_change(
                (('FFlagExample', 'A'),), 0, flags, lambda: 0, lambda: False,
                change_signal=signal, max_hold_seconds=0.4,
            )

        tasks = [asyncio.create_task(wait()) for _ in range(3)]
        await asyncio.sleep(0.02)
        assert reads[0] == 3
        state[0] = (('FFlagExample', 'B'),)
        signal.notify()
        assert await asyncio.wait_for(asyncio.gather(*tasks), timeout=0.1) == [
            ClientSettingsHoldOutcome.CHANGED
        ] * 3
        assert reads[0] == 6
        assert not vars(signal)['_waiters']

    asyncio.run(run())


def test_push_notification_from_another_thread() -> None:
    from fleasion.proxy.client_settings.long_poll import ClientSettingsChangeSignal

    async def run() -> None:
        signal = ClientSettingsChangeSignal()
        state = {'flags': (('FFlagExample', 'A'),)}

        async def publish() -> None:
            await asyncio.sleep(0.01)

            def change() -> None:
                state['flags'] = (('FFlagExample', 'B'),)
                signal.notify()

            await asyncio.to_thread(change)

        task = asyncio.create_task(publish())
        result = await wait_for_client_settings_change(
            (('FFlagExample', 'A'),), 0,
            lambda: state['flags'], lambda: 0, lambda: False,
            change_signal=signal, max_hold_seconds=0.3,
        )
        await task
        assert result == ClientSettingsHoldOutcome.CHANGED
        assert not vars(signal)['_waiters']

    asyncio.run(run())


def test_signal_wait_cleans_up_on_timeout_and_cancellation() -> None:
    from fleasion.proxy.client_settings.long_poll import ClientSettingsChangeSignal

    async def run() -> None:
        signal = ClientSettingsChangeSignal()

        async def wait(limit: float) -> ClientSettingsHoldOutcome:
            return await wait_for_client_settings_change(
                (), 0, lambda: (), lambda: 0, lambda: False,
                change_signal=signal, max_hold_seconds=limit,
            )

        assert await wait(0.005) == ClientSettingsHoldOutcome.EXPIRED
        assert not vars(signal)['_waiters']
        pending = asyncio.create_task(wait(0.2))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not vars(signal)['_waiters']

    asyncio.run(run())


def test_config_manager_notifies_modifier_only_on_relevant_saved_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from fleasion.config import app_config as config_module
    from fleasion.proxy.addons.custom_fflags import CustomFFlagModifier

    folder = tmp_path / 'fleasion'
    monkeypatch.setattr(config_module, 'CONFIG_FILE', folder / 'settings.json')
    monkeypatch.setattr(config_module, 'CONFIGS_FOLDER', folder / 'configs')
    config = config_module.load_app_config()
    config.file.flush()
    received: list[tuple[bool, dict[str, str]]] = []

    def callback() -> None:
        received.append((config.settings.custom_fflags_enabled, config.settings.custom_fflags))

    for field in CUSTOM_FFLAG_FIELDS:

        config.settings.events[field].connect(callback)
    modifier = CustomFFlagModifier(config.settings, settings_file=config.file)
    original = tuple(sorted(modifier.runtime_flags().items()))

    async def run() -> None:
        async def held() -> ClientSettingsHoldOutcome:
            return await wait_for_client_settings_change(
                original, modifier.delivery_generation(),
                lambda: tuple(sorted(modifier.runtime_flags().items())),
                modifier.delivery_generation, lambda: False,
                change_signal=modifier.change_signal, max_hold_seconds=0.5,
            )

        # An unrelated settings write must not wake a held response
        task = asyncio.create_task(held())
        await asyncio.sleep(0.01)
        config.state.time_wasted_seconds += 1
        await asyncio.sleep(0.01)
        assert not task.done()
        assert not received

        # A FastFlag setter wakes the proxy before writing to disk
        config.settings.custom_fflags_enabled = True
        config.settings.custom_fflags = {'FFlagExample': 'A'}
        result = await asyncio.wait_for(task, timeout=0.2)
        assert result == ClientSettingsHoldOutcome.CHANGED
        assert received == [(True, {}), (True, {'FFlagExample': 'A'})]
        assert modifier.runtime_flags()['FFlagExample'] == 'A'
        saved = json.loads((folder / 'settings.json').read_text())
        assert not saved['custom_fflags_enabled']
        assert saved['custom_fflags'] == {}
        assert config.file.has_pending_save

        # Explicit save flushes pending flags without an additional notification
        config.file.flush()
        assert len(received) == 2
        assert not config.file.has_pending_save
        persisted = json.loads((folder / 'settings.json').read_text())
        assert persisted['custom_fflags_enabled']
        assert persisted['custom_fflags'] == {'FFlagExample': 'A'}
        for field in CUSTOM_FFLAG_FIELDS:
            config.settings.events[field].disconnect(callback)
        config.settings.custom_fflags = {'FFlagExample': 'B'}
        assert len(received) == 2
        config.file.flush()

    asyncio.run(run())
