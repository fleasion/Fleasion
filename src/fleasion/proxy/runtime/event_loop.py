"""Run the proxy's event loop, falling back to a Selector loop on broken Windows hosts.

Some Windows machines break the default Proactor loop's socket accepts with
WinError 10014, or break asyncio TLS while blocking TLS works. Asyncio swallows
the accept failure, so the listener just stops answering. The fallback watches
for those signals and lets startup retry once on a SelectorEventLoop.
"""

from __future__ import annotations

import asyncio
import platform
import ssl
from typing import TYPE_CHECKING, Final

from fleasion.config.types import ProxyMode
from fleasion.proxy.system import host_os
from fleasion.proxy.transport.tls import PROXY_TLS_MAX_VERSION
from fleasion.utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

WINDOWS_PROACTOR_ACCEPT_WINERROR: Final = 10014


class RetryWithSelectorError(RuntimeError):
    """Signal the proxy worker to replace a broken Windows Proactor loop."""


def _socket_local_address(socket_obj: object | None) -> object | None:
    getsockname: object = getattr(socket_obj, 'getsockname', None)
    if not callable(getsockname):
        return None
    try:
        return getsockname()
    except OSError:
        return None


def _is_proactor(loop: asyncio.AbstractEventLoop) -> bool:
    return 'proactor' in type(loop).__name__.lower()


class WindowsLoopFallback:
    """Detect a broken Proactor loop and retry the proxy on a Selector loop once."""

    def __init__(self) -> None:
        self.accept_fault = False
        self.missed_loopback_accept = False
        self.selector_attempted = False

    #
    # Running
    #

    def run(self, main: Callable[[], Coroutine[object, object, None]]) -> None:
        """Run ``main``, retrying it on a SelectorEventLoop if it asks to."""
        self.selector_attempted = False
        try:
            asyncio.run(main())
        except RetryWithSelectorError:
            self.selector_attempted = True
            if self.accept_fault:
                reason = f'Proactor accept WinError {WINDOWS_PROACTOR_ACCEPT_WINERROR}'
            elif self.missed_loopback_accept:
                reason = 'unanswered loopback connections'
            else:
                reason = 'Proactor TLS listener failure with healthy blocking TLS'
            log_buffer.log(
                'Proxy', f'Retrying proxy startup with Windows SelectorEventLoop after {reason}'
            )
            asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)

    def retry_reason(
        self, loop: asyncio.AbstractEventLoop | None, *, raw_tls_probe_ok: bool
    ) -> str | None:
        """Why a failed TLS self-test should retry on a Selector loop, or None.

        Only a Proactor loop on Windows retries, only once, and only with a sign
        that the loop is at fault: a swallowed accept failure, or blocking TLS
        that worked where asyncio TLS did not.
        """
        if not host_os.IS_WINDOWS or loop is None or not _is_proactor(loop):
            return None
        if self.selector_attempted:
            return None
        if self.accept_fault:
            return f'Windows Proactor accept WinError {WINDOWS_PROACTOR_ACCEPT_WINERROR}'
        if self.missed_loopback_accept:
            return 'loopback TCP connected but no probe reached the listener'
        if raw_tls_probe_ok:
            return 'asyncio TLS failed while the blocking raw TLS probe passed'
        return None

    #
    # Diagnostics
    #

    @staticmethod
    def is_accept_fault(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> bool:
        exc = context.get('exception')
        if not isinstance(exc, OSError) or context.get('message') != 'Accept failed on a socket':
            return False

        # OSError.winerror only exists on Windows
        winerror: object = getattr(exc, 'winerror', None)
        return (
            host_os.IS_WINDOWS
            and _is_proactor(loop)
            and winerror == WINDOWS_PROACTOR_ACCEPT_WINERROR
        )

    def install_diagnostics(
        self, loop: asyncio.AbstractEventLoop, *, env_proxy_mode: bool, splice: bool
    ) -> None:
        """Log the loop and runtime, and capture accept failures asyncio swallows."""
        self.accept_fault = False
        self.missed_loopback_accept = False
        mode = ProxyMode.ENV if env_proxy_mode else ProxyMode.HOSTS
        tls_mode = (
            'transport=live_tls_splice; local_tls_max=not_applicable'
            if splice
            else f'transport=legacy_ca_mitm; local_tls_max={PROXY_TLS_MAX_VERSION.name}'
        )
        runtime = (
            f'Python {platform.python_version()} ({platform.python_implementation()}); '
            f'OpenSSL={ssl.OPENSSL_VERSION}; {tls_mode}; '
            f'OS={platform.platform()}; machine={platform.machine() or "unknown"}'
        )
        log_buffer.log(
            'ProxyDiag',
            f'Proxy event loop: {type(loop).__name__}; mode={mode}; '
            f'selector_fallback={"yes" if self.selector_attempted else "no"}; {runtime}',
        )
        previous_handler = loop.get_exception_handler()

        def handle(active_loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
            if self.is_accept_fault(active_loop, context) and not self.accept_fault:
                self.accept_fault = True
                exc = context['exception']
                log_buffer.log(
                    'ProxyDiag',
                    'Windows Proactor accept failed after bind: '
                    f'winerror={getattr(exc, "winerror", None)}; '
                    f'errno={getattr(exc, "errno", None)}; '
                    f'loop={type(active_loop).__name__}; mode={mode}; '
                    f'local_address={_socket_local_address(context.get("socket"))}; '
                    f'{runtime}; exception={exc!r}. '
                    'The listener may be closed by asyncio; '
                    'a scoped SelectorEventLoop retry will be attempted.',
                )

            # Keep whatever handling was installed before
            if previous_handler is not None:
                previous_handler(active_loop, context)
            else:
                active_loop.default_exception_handler(context)

        loop.set_exception_handler(handle)
