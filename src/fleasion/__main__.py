"""Fleasion application entry point."""

# ruff: file-ignore[import-outside-top-level]

from __future__ import annotations

import sys

lazy from fleasion.linux_proxy_helper_daemon import main as run_linux_proxy_helper
lazy from fleasion.startup_errors import report_blocked_startup


def main() -> None:
    """Start Fleasion or its bundled Linux proxy helper."""
    if sys.platform == 'darwin' and '--macos-menu-agent' in sys.argv[1:]:
        from fleasion.app.macos_menu_bridge import run_macos_menu_agent

        run_macos_menu_agent()
        return

    if '--linux-proxy-helper' in sys.argv[1:]:
        sys.argv.remove('--linux-proxy-helper')

        run_linux_proxy_helper()
        return

    try:
        from fleasion.app.bootstrap_window import run_ui_first_boot
    except (ImportError, OSError) as exc:
        if not report_blocked_startup(exc):
            raise
        sys.exit(1)

    run_ui_first_boot()


if __name__ == '__main__':
    main()
