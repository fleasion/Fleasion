"""Fleasion's entry in the launch wrapper of Quadra, Nutmeg, Stud and Cordial.

A launch wrapper is a command that a launcher runs around Roblox. Fleasion's
never changes, and starts Roblox as it is unless Fleasion is running. The proxy
address is only in a file that Fleasion keeps locked, so nothing that points at
a closed proxy can stay behind, however Fleasion ends and whatever a launcher
saves meanwhile.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast
lazy import fcntl

lazy import tomlkit
lazy from tomlkit.exceptions import TOMLKitError

from fleasion.utils.linux.client_keys import LinuxClientKey
from fleasion.utils.logging import log_buffer

if TYPE_CHECKING:
    from collections.abc import MutableMapping

_SETTING_NAMES: Final = {
    LinuxClientKey.QUADRA: 'launch_wrapper',
    LinuxClientKey.NUTMEG: 'wrapper_command',
    LinuxClientKey.STUD: 'launchWrapper',
    LinuxClientKey.CORDIAL: 'launch_wrapper',
}
"""What each launcher calls its launch wrapper in its settings."""

WRAPPED_LAUNCHERS: Final = frozenset(_SETTING_NAMES)
"""The launchers that have a launch wrapper."""

_ENTRY: Final = (
    'sh -c \'f="$XDG_RUNTIME_DIR${{FLATPAK_ID:+/app/$FLATPAK_ID}}/fleasion-{key}"; '
    '[ -r "$f" ] && . "$f"; exec "$@"\' fleasion'
)
"""The wrapper command. Everything that may change is in the file it reads."""

_ENTRY_PATTERN: Final = re.compile(
    r"""sh -c (?:'[^']*/fleasion-[a-z]+"[^']*'|"(?:[^"]|"{3})*/fleasion-[a-z]+"{3}(?:[^"]|"{3})*") """
    r'fleasion(?:\s+|$)'
)

_SCRIPT: Final = """\
# Fleasion holds a lock on this file for as long as it runs
flock -n "$f" true
if [ $? -eq 1 ]; then
    case "$ROSEMARY_ENVIRON $*" in
        # Stud starts Studio with the same wrapper
        *{url}*|*/RobloxStudio.app*) ;;
        */cordial-run\\ *) export {variables} ;;
        *) export ROSEMARY_ENVIRON="$ROSEMARY_ENVIRON
{lines}" ;;
    esac
fi
"""
"""What the wrapper runs before Roblox.

``ROSEMARY_ENVIRON`` holds variables for Roblox alone. Cordial's Android Roblox
has no Rosemary around it, so it takes them directly.
"""

_LEADING_VARIABLES: Final = re.compile(
    r"""(?:\s*[A-Za-z_]\w*=(?:'[^']*'|"(?:[^"\\]|\\.)*"|\\.|[^\s'"\\])*(?:\s+|$))*"""
)
"""Nutmeg takes ``NAME=value`` words at the start of its wrapper as variables."""


#
# The wrapper command
#


def _entry(key: LinuxClientKey) -> str:
    """Return the wrapper command, quoted the way a launcher splits it into words."""
    entry = _ENTRY.format(key=key)
    if key is not LinuxClientKey.STUD:
        return entry

    # Qt only knows double quotes, and writes one inside them as three
    command, script, name = entry.split("'")
    return f'{command}"{script.replace('"', '"""')}"{name}'


def _with_entry(key: LinuxClientKey, wrapper: str) -> str:
    """Put Fleasion's entry in front of the user's own wrapper."""
    own = _without_entry(wrapper)
    variables = _LEADING_VARIABLES.match(own) if key is LinuxClientKey.NUTMEG else None
    split = variables.end() if variables is not None else 0
    before = own[:split].rstrip()
    return ' '.join(filter(None, (before, _entry(key), own[split:].lstrip())))


def _without_entry(wrapper: str) -> str:
    return _ENTRY_PATTERN.sub('', wrapper).strip()


#
# The launchers' settings
#


def _read_document(key: LinuxClientKey, settings: Path) -> MutableMapping[str, object]:
    if settings.is_symlink():
        msg = f'Refusing symlink at {settings}'
        raise ValueError(msg)
    if key is LinuxClientKey.QUADRA:
        return cast(
            'MutableMapping[str, object]', tomlkit.parse(settings.read_text(encoding='utf-8'))
        )
    try:
        document: object = json.loads(settings.read_text(encoding='utf-8'))
    except FileNotFoundError:
        # A launcher only writes its settings once something was changed
        return {}
    if not isinstance(document, dict):
        msg = f'Not a JSON object: {settings}'
        raise TypeError(msg)
    return cast('dict[str, object]', document)


def _wrapper_in(key: LinuxClientKey, document: MutableMapping[str, object]) -> str:
    wrapper = document.get(_SETTING_NAMES[key], '')
    if not isinstance(wrapper, str):
        msg = f'The launch wrapper of {key} is not text'
        raise TypeError(msg)
    return str(wrapper)


def _save(settings: Path, text: str) -> None:
    """Replace a settings file in one step, keeping who may read it."""
    settings.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        'w', encoding='utf-8', dir=settings.parent, prefix=f'.{settings.name}.', delete=False
    ) as handle:
        temporary = Path(handle.name)
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        if settings.exists():
            shutil.copymode(settings, temporary)
        temporary.replace(settings)
    finally:
        temporary.unlink(missing_ok=True)


def is_installed(key: LinuxClientKey, settings: Path) -> bool:
    """Whether a launcher's settings hold the current entry."""
    try:
        return _entry(key) in _wrapper_in(key, _read_document(key, settings))
    except OSError, ValueError, TypeError, TOMLKitError:
        return False


def _change(key: LinuxClientKey, settings: Path, *, install: bool) -> bool:
    document = _read_document(key, settings)
    wrapper = _wrapper_in(key, document)
    wanted = _with_entry(key, wrapper) if install else _without_entry(wrapper)
    if wanted == wrapper:
        return True

    # Quadra copies the wrapper to Studio once if Studio has none of its own yet
    if key is LinuxClientKey.QUADRA:
        document.setdefault('studio_launch_wrapper', wrapper)
    document[_SETTING_NAMES[key]] = wanted
    text = (
        tomlkit.dumps(document)
        if key is LinuxClientKey.QUADRA
        else json.dumps(document, indent=2) + '\n'
    )
    _save(settings, text)
    return True


def install(key: LinuxClientKey, settings: Path) -> bool:
    """Add the entry to a launcher's settings, and return whether it's there."""
    try:
        return _change(key, settings, install=True)
    except (OSError, ValueError, TypeError, TOMLKitError) as exc:
        log_buffer.log('Launcher', f'Could not add the launch wrapper to {key}: {exc}')
        return False


def uninstall(key: LinuxClientKey, settings: Path) -> bool:
    """Take the entry out of a launcher's settings, and return whether it's gone."""
    if not settings.exists():
        return True
    try:
        return _change(key, settings, install=False)
    except (OSError, ValueError, TypeError, TOMLKitError) as exc:
        log_buffer.log('Launcher', f'Could not remove the launch wrapper from {key}: {exc}')
        return False


_PROCESS_NAMES: Final = {
    LinuxClientKey.QUADRA: frozenset({'quadra'}),
    LinuxClientKey.STUD: frozenset({'stud', 'stud-ui'}),
    LinuxClientKey.CORDIAL: frozenset({'cordial-shell'}),
}
"""The programs that save a launcher's settings. Nutmeg's is Python, so it isn't here."""


def is_launcher_open(key: LinuxClientKey, proc_root: Path = Path('/proc')) -> bool:
    """Whether a launcher runs that would save its settings over a change."""
    for process in proc_root.glob('[0-9]*'):
        try:
            is_own = process.stat().st_uid == os.getuid()
            name = (process / 'comm').read_text(encoding='utf-8').strip()
            words = (process / 'cmdline').read_bytes().decode(errors='replace').split('\0')
        except OSError, UnicodeError:
            continue
        if not is_own:
            continue
        if key is not LinuxClientKey.NUTMEG:
            if name in _PROCESS_NAMES[key]:
                return True
            continue

        # Only Nutmeg's settings window saves, not a launch
        names = [Path(word).name for word in words if word]
        if 'nutmeg' in names[:4]:
            command = names[names.index('nutmeg') + 1 :][:1]
            if command in ([], ['settings']):
                return True
    return False


#
# The proxy address
#


class ProxyFile:
    """The file the entry reads, for a launcher and its Flatpak, while Fleasion runs."""

    def __init__(self) -> None:
        self._files: dict[Path, int] = {}

    def publish(self, key: LinuxClientKey, app_id: str, proxy_url: str, lines: str) -> None:
        """Send Players that start from now on through the proxy."""
        self.withdraw()
        runtime = os.environ.get('XDG_RUNTIME_DIR')
        if not runtime:
            log_buffer.log('Launcher', 'No XDG_RUNTIME_DIR, so launch wrappers have no effect')
            return

        # Flatpak shows a sandbox only its own folder of these
        script = _SCRIPT.format(url=proxy_url, lines=lines, variables=lines.replace('\n', ' '))
        for folder in (Path(runtime), Path(runtime, 'app', app_id)):
            path = folder / f'fleasion-{key}'
            try:
                self._files[path] = self._write_locked(path, script)
            except OSError as exc:
                log_buffer.log('Launcher', f'Could not write {path}: {exc}')

    @staticmethod
    def _write_locked(path: Path, script: str) -> int:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            os.write(descriptor, script.encode())
            Path(name).replace(path)
        except OSError:
            os.close(descriptor)
            Path(name).unlink(missing_ok=True)
            raise
        return descriptor

    def withdraw(self) -> None:
        """Let Players start without the proxy again."""
        for path, descriptor in self._files.items():
            # A restarted Fleasion may have written its own by now
            try:
                if path.stat().st_ino == os.fstat(descriptor).st_ino:
                    path.unlink()
            except OSError:
                pass
            os.close(descriptor)
        self._files.clear()


proxy_file: Final = ProxyFile()

pending: Final[set[LinuxClientKey]] = set()
"""Launchers whose settings may still need the entry added or removed."""
