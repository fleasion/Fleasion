"""The benchmarks still run against the current code."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


@pytest.mark.parametrize(
    'arguments',
    [
        (
            'benchmark_proxy.py',
            '--iterations=1',
            '--include-file',
            '--include-batch',
            '--include-scraper',
            '--include-json',
        ),
        ('benchmark_glass.py', '--iterations=2'),
    ],
    ids=['proxy', 'glass'],
)
def test_benchmark_runs(tmp_path: Path, arguments: tuple[str, ...]) -> None:
    script, *options = arguments
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *options],
        env=os.environ | {'QT_QPA_PLATFORM': 'offscreen', 'HOME': str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    # Each benchmark also checks that the results of what it times are right
    assert result.returncode == 0, result.stderr
