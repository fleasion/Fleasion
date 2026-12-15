"""Test, check and rebuild libfleasion, Fleasion's Rust core, on any platform."""

from __future__ import annotations

import argparse
import logging
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from ._logger import setup_script_logging

log = logging.getLogger(__name__)


REPO_DIR = Path(__file__).resolve().parents[3]
CRATE_DIR = REPO_DIR / 'libfleasion'
PACKAGE_DIR = CRATE_DIR / 'python' / 'libfleasion'


class _RustArgumentParser(argparse.ArgumentParser):
    """Argument parser for the libfleasion development command."""

    def __init__(self) -> None:
        super().__init__(description="Test, check and rebuild libfleasion, Fleasion's Rust core.")
        self.add_argument(
            'command',
            choices=('test', 'check', 'fmt', 'clean'),
            help=(
                'test: Rust and Python tests; check: formatting, lints and types; '
                'fmt: format the sources; clean: rebuild the compiled module from scratch'
            ),
        )


def _run(*command: str, cwd: Path) -> None:
    """Run a command, raising CalledProcessError if it fails."""
    log.info(f'Running {shlex.join(command)}')
    # With the python feature the crate links against Python, so Cargo builds
    # against this interpreter
    environment = os.environ | {'PYO3_PYTHON': sys.executable}
    subprocess.run(command, cwd=cwd, env=environment, check=True, shell=False)


def _cargo() -> str:
    """Find Cargo, or explain how to install it."""
    cargo = shutil.which('cargo')
    if cargo is None:
        msg = 'Cargo was not found on PATH. Install Rust from https://rustup.rs/'
        raise RuntimeError(msg)
    return cargo


def _python_tool(*arguments: str) -> tuple[str, ...]:
    """A command running a Python tool from this environment, without nesting uv run."""
    return (sys.executable, '-m', *arguments)


def test() -> None:
    """Run the Rust tests, then the Python tests for libfleasion.

    The Rust tests build without the python feature, so they need no libpython.
    The Python tests cover the bindings, through the module uv builds.
    """
    _run(_cargo(), 'test', '--locked', cwd=CRATE_DIR)
    tests = sorted(
        path.relative_to(REPO_DIR).as_posix()
        for path in REPO_DIR.glob('tests/test_libfleasion_*.py')
    )
    _run(*_python_tool('pytest', '-q', *tests), cwd=REPO_DIR)


def check() -> None:
    """Check the Rust and Python sources' formatting, lints and types."""
    cargo = _cargo()
    _run(cargo, 'fmt', '--check', cwd=CRATE_DIR)

    # Lint the crate both as plain Rust and as the Python package builds it
    for features in ((), ('--features', 'python,mimalloc')):
        _run(
            cargo,
            'clippy',
            '--locked',
            '--all-targets',
            *features,
            '--',
            '-D',
            'warnings',
            cwd=CRATE_DIR,
        )

    _run(*_python_tool('ruff', 'format', '--check', 'libfleasion'), cwd=REPO_DIR)
    _run(*_python_tool('ruff', 'check', 'libfleasion'), cwd=REPO_DIR)
    _run(*_python_tool('pyright', 'libfleasion/python'), cwd=REPO_DIR)


def fmt() -> None:
    """Format the Rust and Python sources."""
    _run(_cargo(), 'fmt', cwd=CRATE_DIR)
    _run(*_python_tool('ruff', 'format', 'libfleasion'), cwd=REPO_DIR)


def clean() -> None:
    """Remove the compiled module, then build and install a fresh one.

    A leftover module in libfleasion/python/libfleasion/ can shadow a newer build. uv
    does not notice one is gone, because no file in its cache-keys changed, so
    libfleasion is reinstalled explicitly.
    """
    modules = [*PACKAGE_DIR.glob('_native*.so'), *PACKAGE_DIR.glob('_native*.pyd')]
    for module in sorted(modules):
        log.info(f'Removing {module.relative_to(REPO_DIR).as_posix()}')
        module.unlink()

    # uv run puts its own path in UV
    uv = os.environ.get('UV') or shutil.which('uv') or 'uv'
    _run(uv, 'sync', '--inexact', '--reinstall-package', 'libfleasion', cwd=REPO_DIR)


COMMANDS = {'test': test, 'check': check, 'fmt': fmt, 'clean': clean}


def main(arguments: list[str] | None = None) -> int:
    """Run the libfleasion development command named on the command line."""
    options = _RustArgumentParser().parse_args(arguments)
    setup_script_logging()

    if not (CRATE_DIR / 'Cargo.toml').is_file():
        log.error(f'libfleasion was not found at {CRATE_DIR}; run this from a Fleasion checkout')
        return 1

    # A failing tool has already printed why, so pass on only its exit code
    try:
        COMMANDS[options.command]()
    except subprocess.CalledProcessError as error:
        return error.returncode
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
