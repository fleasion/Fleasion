"""First-run onboarding, proxy migration, and desktop startup settings."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QMessageBox, QWidget

from fleasion.app.dialogs.common import visible_parent_widget, window_handle
from fleasion.app.elevation import is_admin, relaunch_as_admin
from fleasion.config.types import ProxyMode
from fleasion.localization import tr
from fleasion.utils import (
    CONFIG_DIR,
    log_buffer,
)
lazy from fleasion.utils.integration import autostart, shortcuts as desktop_integration

if TYPE_CHECKING:
    from fleasion.app.dialogs.onboarding import StartupOptions
    from fleasion.app.tray import SystemTray
    from fleasion.config import ConfigManager


def prompt_reset_unreadable_settings(error_path: str) -> bool:
    """Offer an explicit destructive reset, defaulting to preserving the file."""
    prompt = QMessageBox()
    prompt.setWindowTitle(tr('app.settings_load_failed.title'))
    prompt.setIcon(QMessageBox.Icon.Warning)
    prompt.setText(tr('app.settings_load_failed.message'))
    prompt.setInformativeText(tr('app.settings_load_failed.details', path=error_path))
    exit_button = prompt.addButton(
        tr('app.settings_load_failed.exit'), QMessageBox.ButtonRole.RejectRole
    )
    reset_button = prompt.addButton(
        tr('app.settings_load_failed.reset'), QMessageBox.ButtonRole.DestructiveRole
    )
    prompt.setDefaultButton(exit_button)
    prompt.setEscapeButton(exit_button)
    prompt.exec()
    return prompt.clickedButton() is reset_button


def prepare_env_proxy_migration(config_manager: ConfigManager) -> bool:
    """Apply the one-time Env Proxy default migration without prompting."""
    if config_manager.env_proxy_migration_v1_complete:
        return False
    if sys.platform == 'darwin':
        # Native macOS cannot enable the proxy, so this migration is obsolete
        config_manager.env_proxy_migration_v1_complete = True
        return False

    # Save the new default before marking migration complete so it cannot
    # silently overwrite a later manual choice of Hosts File mode
    config_manager.proxy_mode = ProxyMode.ENV
    config_manager.env_proxy_migration_v1_complete = True

    # Only existing users need the monitor to preserve a running Player session
    return bool(config_manager.first_time_setup_complete)


def should_sync_autostart_on_launch(run_on_boot: bool) -> bool:
    if not run_on_boot:
        return False
    if sys.platform == 'darwin':
        return not is_admin()
    if sys.platform.startswith('linux'):
        return True
    if sys.platform == 'win32':
        return True
    return False


def refresh_run_on_boot_ui(tray: SystemTray | None, enabled: bool) -> None:
    if tray is not None and hasattr(tray, 'run_on_boot_action'):
        tray.run_on_boot_action.setChecked(enabled)
    if tray is not None:
        tray.refresh_settings_tab()


def refresh_desktop_integration_ui(tray: SystemTray | None, enabled: bool) -> None:
    if tray is not None and hasattr(tray, 'desktop_integration_action'):
        tray.desktop_integration_action.setChecked(enabled)
    if tray is not None:
        tray.refresh_settings_tab()


def show_run_on_boot_failure(
    parent: QWidget | None, proxy_mode: str | None = None, *, enabled: bool = True
) -> bool:
    msg = QMessageBox(parent)
    msg.setWindowTitle(
        tr('app.run_on_boot_needs_repair')
        if enabled
        else tr('app.run_on_boot_could_not_be_disabled')
    )
    msg.setIcon(QMessageBox.Icon.Warning)
    if sys.platform == 'win32':
        if enabled:
            msg.setText(
                tr(
                    'app.fleasion_could_not_update_its_run_on',
                    value0=autostart.windows_autostart_privilege_hint(proxy_mode),
                )
            )
        else:
            msg.setText(tr('app.fleasion_could_not_remove_its_legacy_run'))
    else:
        msg.setText(tr('app.failed_to_register_autostart_check_the_application'))

    repair_button = None
    if sys.platform == 'win32':
        repair_label = tr('app.autostart.repair_now') if enabled else tr('app.autostart.remove_now')
        repair_button = msg.addButton(repair_label, QMessageBox.ButtonRole.AcceptRole)
        ignore_button = msg.addButton(
            tr('app.keep_run_on_boot_enabled'), QMessageBox.ButtonRole.RejectRole
        )
        msg.setDefaultButton(ignore_button)
    else:
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
    msg.exec()

    if repair_button is not None and msg.clickedButton() == repair_button:
        repair_args = '--repair-autostart' if enabled else '--repair-autostart --disable-autostart'
        if relaunch_as_admin(
            extra_args=repair_args,
            parent_hwnd=window_handle(parent),
            wait_for_completion=True,
        ):
            log_buffer.log(
                'Autostart',
                'Elevated autostart repair completed'
                if enabled
                else 'Elevated legacy autostart-task removal completed',
            )
            msg.setWindowTitle(
                tr('app.run_on_boot_fixed') if enabled else tr('app.run_on_boot_disabled')
            )
            msg.setIcon(QMessageBox.Icon.Information)
            if enabled:
                msg.setText(tr('app.it_worked_fleasion_repaired_the_run_on'))
            else:
                msg.setText(tr('app.it_worked_fleasion_removed_the_legacy_run'))
            msg.setStandardButtons(QMessageBox.StandardButton.Ok)
            msg.exec()
            return True
        log_buffer.log(
            'Autostart',
            'Elevated autostart repair did not complete successfully'
            if enabled
            else 'Elevated legacy autostart-task removal did not complete successfully',
        )
        msg.setWindowTitle(
            tr('app.run_on_boot_repair_incomplete')
            if enabled
            else tr('app.run_on_boot_disable_incomplete')
        )
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(tr('app.fleasion_could_not_confirm_that_the_run'))
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.exec()
    return False


def show_desktop_integration_failure(parent: QWidget | None) -> None:
    msg = QMessageBox(parent)
    msg.setWindowTitle(tr('app.desktop_integration_failed'))
    msg.setIcon(QMessageBox.Icon.Warning)
    msg.setText(tr('app.failed_to_create_desktop_start_menu_integration'))
    msg.exec()


def complete_first_time_setup(
    config_manager: ConfigManager, tray: SystemTray, options: StartupOptions
) -> None:
    """Apply the confirmed integrations once the tray is ready."""
    try:
        desktop_ok = desktop_integration.sync_desktop_integration(
            enabled=options.desktop_integration
        )
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        desktop_ok = False
        log_buffer.log('DesktopIntegration', f'First-time desktop integration failed: {exc}')

    try:
        boot_ok = autostart.sync_autostart(
            enabled=options.run_on_boot,
            config_dir=CONFIG_DIR,
            proxy_mode=config_manager.proxy_mode,
        )
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        boot_ok = False
        log_buffer.log('Autostart', f'First-time run on boot failed: {exc}')

    # Only record what was actually created
    config_manager.run_on_boot = options.run_on_boot and boot_ok
    config_manager.desktop_integration = options.desktop_integration and desktop_ok
    refresh_run_on_boot_ui(tray, config_manager.run_on_boot)
    refresh_desktop_integration_ui(tray, config_manager.desktop_integration)

    if options.run_on_boot and not boot_ok:
        show_run_on_boot_failure(visible_parent_widget(), config_manager.proxy_mode)
    if options.desktop_integration and not desktop_ok:
        show_desktop_integration_failure(visible_parent_widget())

    config_manager.env_proxy_migration_v1_complete = True
    config_manager.first_time_setup_complete = True

    # Finishing setup is written at once, so a crash can't bring it back
    config_manager.save()
