"""One-time upgrades of the machine run in order, and once each."""

from __future__ import annotations

import subprocess
import sys

import pytest

from fleasion.app import migrations
from fleasion.app.migrations import run_migrations
from fleasion.config.settings import AppState


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of three stand-in migrations, as they run."""
    names: list[str] = []
    monkeypatch.setattr(
        migrations,
        'MIGRATIONS',
        tuple(lambda name=name: names.append(name) for name in ('one', 'two', 'three')),
    )
    return names


def test_all_run_in_order_and_only_once(ran: list[str]) -> None:
    state = AppState()

    run_migrations(state)
    run_migrations(state)

    assert ran == ['one', 'two', 'three']
    assert state.migrations_run == 3


def test_only_new_ones_run(ran: list[str]) -> None:
    run_migrations(AppState(migrations_run=2))

    assert ran == ['three']


def test_a_newer_builds_count_is_kept(ran: list[str]) -> None:
    state = AppState(migrations_run=5)

    run_migrations(state)

    assert not ran
    assert state.migrations_run == 5


def test_a_failure_holds_up_the_rest_until_it_succeeds(
    ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = True

    def _two() -> None:
        if failing:
            raise PermissionError
        ran.append('two')

    first, _, last = migrations.MIGRATIONS
    monkeypatch.setattr(migrations, 'MIGRATIONS', (first, _two, last))
    state = AppState()

    run_migrations(state)
    assert ran == ['one']
    assert state.migrations_run == 1

    failing = False
    run_migrations(state)
    assert ran == ['one', 'two', 'three']


def test_a_machine_that_is_up_to_date_never_loads_them() -> None:
    script = (
        'import sys\n'
        'from fleasion.app.migrations import MIGRATIONS, run_migrations\n'
        'from fleasion.config.settings import AppState\n'
        'run_migrations(AppState(migrations_run=len(MIGRATIONS)))\n'
        "assert 'fleasion.app.moved_folders' not in sys.modules\n"
    )
    subprocess.run([sys.executable, '-c', script], check=True, timeout=60)
