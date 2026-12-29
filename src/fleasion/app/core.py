"""Desktop application assembly and startup."""

from __future__ import annotations

import atexit
import contextlib
import os
import platform
import sys
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QSharedMemory, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMessageBox,
    QVBoxLayout,
)

from fleasion.app.cli import consume_launch_requests, parse_application_args
from fleasion.app.compatibility import CompatibilityBoundaryError, call_compatibility_boundary
from fleasion.app.dialogs.auth import schedule_startup_auth_check
from fleasion.app.dialogs.common import (
    show_admin_required_dialog,
    visible_parent_widget,
    window_handle,
)
from fleasion.app.dialogs.hosts import show_env_proxy_stale_hosts_dialog
from fleasion.app.dialogs.permissions import show_roblox_permission_failure
from fleasion.app.dialogs.proxy import (
    ProxyErrorInvoker,
    disable_proxy_features_after_start_failure,
    manual_upstream_unusable,
)
from fleasion.app.dialogs.startup import (
    complete_first_time_setup,
    offer_linux_helper_update,
    prepare_env_proxy_migration,
    prompt_reset_unreadable_settings,
    should_sync_autostart_on_launch,
    show_desktop_integration_failure,
    show_run_on_boot_failure,
)
from fleasion.app.dialogs.yama import YamaWarningInvoker
from fleasion.app.elevation import is_admin, relaunch_as_admin
from fleasion.app.macos_reopen import REOPEN_ARM_DELAY_MS, install_macos_reopen_handler
from fleasion.app.migrations import run_migrations
from fleasion.app.native_dialogs import application_arguments, use_portal_when_available
from fleasion.app.process_control import (
    SINGLE_INSTANCE_CONTROL_SERVER as _SINGLE_INSTANCE_CONTROL_SERVER,
    kill_other_fleasion_instances,
    request_other_fleasion_instances_exit as _request_other_fleasion_instances_exit,
)
from fleasion.app.qt_runtime import (
    configure_opengl_for_legacy_viewers,
    install_gui_sigint_handler,
    report_linux_gui_dependencies,
)
from fleasion.app.repairs import (
    cleanup_hosts_once,
    repair_autostart_once,
    repair_roblox_permissions_once,
    repair_windows_firewall_once,
)
from fleasion.app.restart_handoff import (
    join_restart_handoff,
    publish_restart_handoff,
    restart_abort_requested,
)
from fleasion.app.roblox_launch import (
    RobloxUrlEventFilter,
    arm_windows_gdk_env_proxy_when_ready,
    create_env_proxy_lifecycle,
    launch_roblox_uri_for_instance,
    request_running_instance_launch,
    roblox_uri_from_argv,
)
from fleasion.app.roblox_monitor import RobloxExitMonitor
from fleasion.app.shutdown import restore_modifications, unlock_modifications
from fleasion.app.single_instance import (
    SINGLE_INSTANCE_KEY,
    claim_single_instance,
    is_held_by_another_instance,
    single_instance_state,
    start_single_instance_control_server,
)
from fleasion.app.startup_tasks import StartupTasks
from fleasion.app.tray import SystemTray
from fleasion.config import ConfigFolderWatcher
from fleasion.config.app_config import AppConfig
from fleasion.config.settings_file import SettingsFile, SettingsLoadError
from fleasion.config.types import ProxyDebugMode, ProxyMode, UpstreamMode
from fleasion.gui.preserved_traffic import TRAFFIC_FILE
from fleasion.gui.theme import ThemeManager
from fleasion.localization import apply_language_direction, set_language, tr
from fleasion.metadata import APP_METADATA
from fleasion.modifications import ModificationManager
from fleasion.proxy.master import ProxyMaster
from fleasion.proxy.options import RuntimeOptions
from fleasion.proxy.replacement_index import ReplacementIndex
from fleasion.proxy.system import windows_tcp
from fleasion.proxy.types import ProxyStartError
from fleasion.utils import (
    LOG_FILE,
    get_icon_path,
    log_buffer,
    run_in_thread,
    start_update_check,
    time_tracker,
)
from fleasion.utils.linux.client_keys import LinuxClientRuntime
from fleasion.utils.linux.yama_ptrace import read_ptrace_scope, set_warning_callback
from fleasion.utils.macos.rosemary import gate as macos_rosemary_gate
from fleasion.utils.qt.diagnostics import install_qt_message_logging
from fleasion.utils.windows.microprofiler import start_microprofiler
from fleasion.widgets.style import ButtonOrderStyle
lazy from fleasion.app.dialogs.macos_rosemary_notice import show_macos_rosemary_notice
lazy from fleasion.app.dialogs.onboarding import prompt_first_time_setup
lazy from fleasion.app.dialogs.player_elevation import show_player_warning
lazy from fleasion.app.launch_wrappers import LaunchWrapperUpdates
lazy from fleasion.app.macos_menu_bridge import MacOSMenuBridge
lazy from fleasion.gui.macos_rosemary_updates import start_rosemary_update_check
lazy from fleasion.modifications.macos_bootstrapper_bridge import MacBootstrapperBridge
lazy from fleasion.utils.linux import desktop as platform_linux, proxy_helper as linux_proxy_helper
lazy from fleasion.utils.linux.legacy_blur import restore_legacy_blur
lazy from fleasion.utils.macos import desktop as platform_macos, proxy_helper as macos_proxy_helper
lazy from fleasion.utils.macos.rosemary.memory import shutdown_active_session
lazy from fleasion.utils.roblox import accounts
lazy from fleasion.utils.windows import desktop as platform_windows
lazy from fleasion.utils.windows.player_elevation import take_warning

if TYPE_CHECKING:
    from PySide6.QtGui import QSessionManager


def _load_app_config_with_reset_prompt(*, suppress_dashboard: bool) -> AppConfig:
    """Never reset unreadable saved settings without an explicit GUI decision."""
    try:
        return AppConfig.load()
    except SettingsLoadError as error:
        log_buffer.log('Config', f'Settings could not be loaded: {error}')
        if suppress_dashboard or not prompt_reset_unreadable_settings(str(error.path)):
            sys.exit(1)
        try:
            SettingsFile.reset(error.path)
            return AppConfig.load()
        except (OSError, SettingsLoadError) as reset_error:
            QMessageBox.critical(
                None,
                tr('app.settings_load_failed.title'),
                tr('app.settings_load_failed.reset_failed', error=str(reset_error)),
            )
            sys.exit(1)


def restore_system(proxy_master: ProxyMaster, mod_manager: ModificationManager) -> None:
    """Stop the proxy, save what it cached and put the Roblox files back."""
    # Files that are still locked can't be restored
    unlock_modifications(mod_manager)
    proxy_master.stop()

    # A pending save would be lost, and the proxy can't add to the index any more
    if not proxy_master.cache_manager.flush_index():
        log_buffer.log('Scraper', 'The cache index could not be saved before exiting')

    restore_modifications(mod_manager)


def run_application() -> None:
    """Assemble and run the Fleasion desktop application."""
    args = parse_application_args()
    if args.fleasion_gdk_debugger:
        sys.exit(platform_windows.run_gdk_debugger_command_line())
    if args.cleanup_hosts:
        sys.exit(cleanup_hosts_once())
    if args.repair_autostart:
        sys.exit(
            repair_autostart_once(
                args.fleasion_requesting_user_sid,
                enabled=not args.disable_autostart,
                proxy_mode=args.autostart_proxy_mode,
            )
        )
    if args.repair_roblox_permissions:
        sys.exit(repair_roblox_permissions_once(args.fleasion_requesting_user_sid))
    if args.repair_firewall:
        sys.exit(repair_windows_firewall_once())
    pending_roblox_uri = roblox_uri_from_argv()
    if args.install_linux_privileged_helper:
        if not sys.platform.startswith('linux'):
            print(
                'Linux privileged helper installation is only supported on Linux.',
                file=sys.stderr,
            )
            sys.exit(1)

        result = linux_proxy_helper.install_privileged_helper()
        if not result.get('ok'):
            print(
                f'Failed to install Linux privileged helper: {result.get("error") or result}',
                file=sys.stderr,
            )
            sys.exit(1)
        print(f'Installed Linux privileged helper: {result["helper"]}')
        print(f'Installed Polkit policy: {result["policy"]}')
        sys.exit(0)

    suppress_dashboard = args.no_dashboard
    log_buffer.log('App', f'Version {APP_METADATA.version_label}')

    # Frozen GUI builds do not have a useful console for Qt's native warnings
    # Capture warnings/errors in the normal rotating log before Qt/OpenGL setup
    install_qt_message_logging()
    log_buffer.log(
        'App',
        'Runtime '
        f'{platform.system()} {platform.release()} ({platform.version()}) '
        f'{platform.machine()}; Python {platform.python_version()}; '
        f'frozen={bool(getattr(sys, "frozen", False))}',
    )
    log_buffer.log(
        'Qt',
        'Graphics env: '
        f'QT_OPENGL={os.environ.get("QT_OPENGL", "<unset>")}, '
        f'QT_QPA_PLATFORM={os.environ.get("QT_QPA_PLATFORM", "<unset>")}, '
        f'QT_ANGLE_PLATFORM={os.environ.get("QT_ANGLE_PLATFORM", "<unset>")}',
    )

    current_platform = platform.system()
    if current_platform not in {'Windows', 'Darwin', 'Linux'}:
        app = QApplication(sys.argv)
        QMessageBox.critical(
            None,
            tr('app.unsupported_operating_system'),
            tr('app.fleasion_supports_windows_macos_and_linux_this'),
            QMessageBox.StandardButton.Ok,
        )
        sys.exit(1)

    # The profiler is opt-in so normal releases do not collect diagnostics
    microprofiler = start_microprofiler(enabled=args.microprofile)
    if microprofiler is not None:
        log_buffer.log('MicroProfiler', f'Writing diagnostics to {microprofiler.output_path}')

    configure_opengl_for_legacy_viewers()

    # Qt introduces the app to the desktop portal by this name, which only works
    # before the portal's platform theme makes the first call
    if sys.platform.startswith('linux'):
        QApplication.setDesktopFileName('fleasion')

    # Create Qt application
    app = QApplication(application_arguments(sys.argv))
    use_portal_when_available(app)
    _sigint_timer = install_gui_sigint_handler(app)
    single_instance_state.app = app
    roblox_url_event_filter = RobloxUrlEventFilter(app)
    if sys.platform == 'darwin':
        # Qt only sends QFileOpenEvent on macOS, and an application-wide
        # filter runs Python for every event in the process
        app.installEventFilter(roblox_url_event_filter)
    # Dialogs shown before the theme is applied keep the Windows button order too
    app.setStyle(ButtonOrderStyle(app.style().objectName()))
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_METADATA.name)
    app.setApplicationDisplayName(APP_METADATA.name)
    if icon_path := get_icon_path():
        app.setWindowIcon(QIcon(str(icon_path)))
        if sys.platform == 'darwin':
            platform_macos.set_application_icon(icon_path)

    if sys.platform == 'darwin' and is_admin():
        QMessageBox.critical(
            None,
            tr('app.do_not_run_with_sudo'),
            tr('app.run_fleasion_as_your_normal_macos_user_2'),
        )
        sys.exit(1)

    # Verified replacements use a three-phase protocol. The final child first
    # proves it survived imports/platform initialization (and, on Windows, UAC)
    # but waits here while the old process still owns both its working Env Proxy
    # and the single-instance slot. Only the parent can release that slot
    restart_handoff: tuple[str, int] | None = None
    restart_handoff_token = args.restart_handoff_token
    restart_handoff_parent_pid = args.restart_handoff_parent_pid
    if restart_handoff_token is not None or restart_handoff_parent_pid is not None:
        if restart_handoff_token is None or restart_handoff_parent_pid is None:
            log_buffer.log('Restart', 'Verified replacement could not enter the handoff protocol')
            sys.exit(1)
        if (
            restart_handoff_parent_pid <= 0
            or args.kill_others
            or (sys.platform == 'win32' and not is_admin())
            or not join_restart_handoff(
                restart_handoff_token,
                restart_handoff_parent_pid,
            )
        ):
            log_buffer.log('Restart', 'Verified replacement could not enter the handoff protocol')
            sys.exit(1)
        restart_handoff = (restart_handoff_token, restart_handoff_parent_pid)

    # Gracefully release the existing instance before claiming shared memory
    # The preserve command reaches the old lifecycle controller before its
    # proxy stops, so an Env Player can be adopted by this replacement
    if args.kill_others:
        _request_other_fleasion_instances_exit(
            preserve_env_proxy_player=args.preserve_env_proxy_player
        )

    # Single instance check
    # When we've just been relaunched via UAC elevation, the non-elevated
    # instance may not have fully exited yet, leaving stale shared memory
    # If we're admin, forcibly attach-and-detach to clear it so the
    # elevated instance can take over cleanly
    if is_admin():
        # If launched with --kill-others, kill before clearing stale memory so
        # the shared memory slot is freed by the time we try to claim it
        if args.kill_others:
            kill_other_fleasion_instances()

            time.sleep(0.3)
        stale = QSharedMemory(SINGLE_INSTANCE_KEY)
        if stale.attach():
            stale.detach()

    if is_held_by_another_instance(claim_single_instance()):
        # Another instance is already running
        if pending_roblox_uri and request_running_instance_launch(pending_roblox_uri):
            sys.exit(0)
        if suppress_dashboard:
            sys.exit(0)
        # Non-admin processes cannot use taskkill on elevated processes — it
        # silently does nothing.  Branch on whether WE are admin rather than
        # trying to inspect the other process's token cross-privilege
        msg_box = QMessageBox()
        msg_box.setWindowTitle(tr('app.already_running'))
        msg_box.setText(tr('app.another_instance_of_fleasion_is_already_running'))
        msg_box.setIcon(QMessageBox.Icon.Warning)

        # Set icon if available

        msg_box.setInformativeText(tr('app.do_you_want_to_run_another_instance'))

        if is_admin() or sys.platform == 'darwin' or sys.platform.startswith('linux'):
            # Already elevated — can kill any process directly
            kill_others_button = msg_box.addButton(
                tr('app.kill_others'), QMessageBox.ButtonRole.AcceptRole
            )
            kill_requires_elevation = False
        else:
            # Not admin — taskkill on an elevated process silently fails
            # A single "Elevate & Kill Others" relaunches as admin with
            # --kill-others so the elevated copy handles it automatically
            kill_others_button = msg_box.addButton(
                tr('app.elevate_kill_others_recommended'),
                QMessageBox.ButtonRole.AcceptRole,
            )
            kill_requires_elevation = True

        msg_box.addButton(tr('app.run_anyway_bad'), QMessageBox.ButtonRole.AcceptRole)
        cancel_button = msg_box.addButton(tr('app.cancel'), QMessageBox.ButtonRole.RejectRole)
        msg_box.setDefaultButton(cancel_button)

        msg_box.exec()

        if msg_box.clickedButton() == cancel_button:
            sys.exit(0)

        if msg_box.clickedButton() == kill_others_button:
            if kill_requires_elevation:
                # Relaunch elevated with --kill-others.  The elevated copy will
                # kill the running instance before claiming the shared memory
                # slot — no second dialog shown
                launched = relaunch_as_admin(extra_args='--kill-others')
                if launched:
                    sys.exit(0)
                # UAC denied — the existing admin instance is still running
                # There is no point continuing as a read-only copy alongside it,
                # so exit cleanly
                sys.exit(0)
            else:
                kill_other_fleasion_instances()
                claim_single_instance()

        # If "Run Anyway" is clicked, we proceed without the lock, which the other
        # instance still holds. A restart claims it if that instance is gone by then

    # Load the settings before the elevation gate so the non-elevated
    # process can still build the prompt UI and show a fallback dialog
    app_config = _load_app_config_with_reset_prompt(suppress_dashboard=suppress_dashboard)
    run_migrations(app_config.state)

    set_language(app_config.settings.language)
    apply_language_direction(app)
    ThemeManager.follow(app_config.settings)
    if sys.platform.startswith('linux'):
        restore_legacy_blur()
        platform_linux.set_rosemary_paths(
            app_config.settings.rosemary_app_path,
            app_config.settings.rosemary_binary_path,
            app_config.settings.rosemary_prefix_path,
        )

    # First run: the theme is already applied, so setup opens in Glass. Exiting
    # setup quits before any background service starts
    startup_options = None
    if not suppress_dashboard and not app_config.state.first_time_setup_complete:
        startup_options = prompt_first_time_setup(app, app_config)
        if startup_options is None:
            return

    # Setup may have just chosen the Linux client, so apply it only now
    if sys.platform.startswith('linux'):
        platform_linux.set_linux_client_preference(app_config.settings.linux_client)
    accounts.pool.start()
    app.aboutToQuit.connect(accounts.pool.stop)

    env_proxy_migration_pending = prepare_env_proxy_migration(app_config)
    if sys.platform == 'darwin':

        def _clear_legacy_macos_proxy_hosts() -> None:
            if (
                macos_proxy_helper.helper_status() is not None
                and not macos_proxy_helper.helper_clear_hosts()
            ):
                log_buffer.log('Proxy', 'Could not clear old macOS proxy host redirects')

        run_in_thread(_clear_legacy_macos_proxy_hosts)()

    # Diagnostics for this run only, never saved
    runtime = RuntimeOptions(
        proxy_debug=(args.proxy_debug_mode or ProxyDebugMode.FULL) if args.proxy_debug else None
    )

    # Gate non-admin launches before opening the usable GUI. Some Windows setups
    # show UAC as a taskbar item instead of foregrounding it, so startup must
    # block here until UAC is accepted, denied, or fails
    admin_prompt_needed = (
        sys.platform == 'win32'
        and app_config.settings.proxy_features_enabled
        and app_config.settings.proxy_mode is not ProxyMode.ENV
        and not is_admin()
    )
    if sys.platform == 'darwin':
        # A checked preference does not grant early native interception
        start_proxy = (
            app_config.settings.proxy_features_enabled
            and app_config.settings.macos_rosemary_enabled
            and app_config.settings.proxy_mode is ProxyMode.ENV
        )
    else:
        start_proxy = app_config.settings.proxy_features_enabled and not admin_prompt_needed

    # Start tracking time wasted from the stored total
    time_tracker.init(app_config.state.time_wasted_seconds)

    # Exit handlers run after Qt's, so write the final total straight away
    def _save_time_wasted() -> None:
        time_tracker.save(app_config.state)
        app_config.file.flush()

    atexit.register(_save_time_wasted)
    time_tracker.save_regularly(app_config.state, app)

    proxy_error_invoker = ProxyErrorInvoker()
    proxy_error_invoker.show_proxy_error.connect(proxy_error_invoker.handle_proxy_error)
    yama_warning_invoker = YamaWarningInvoker()
    if sys.platform.startswith('linux'):
        set_warning_callback(yama_warning_invoker.show_warning.emit)
        app.aboutToQuit.connect(lambda: set_warning_callback(None))
    tray_ref: dict[str, SystemTray | None] = {'tray': None}

    def _refresh_config_surfaces() -> None:
        tray = tray_ref.get('tray')
        dashboard = getattr(tray, 'dashboard_window', None)
        if dashboard is not None:

            def _refresh_dashboard() -> None:
                dashboard.refresh_configs_from_disk()

            try:
                call_compatibility_boundary(_refresh_dashboard)
            except CompatibilityBoundaryError as wrapped:
                log_buffer.log(
                    'Config',
                    f'Failed to refresh Dashboard after the configs changed: {wrapped.cause}',
                )

    config_folder_watcher = ConfigFolderWatcher(
        app_config.profiles,
        parent=app,
        parent_provider=visible_parent_widget,
    )
    config_folder_watcher.configs_changed.connect(_refresh_config_surfaces)
    app.aboutToQuit.connect(app_config.file.flush)
    app.aboutToQuit.connect(config_folder_watcher.stop)

    def _revert_unusable_manual_upstream() -> None:
        if not manual_upstream_unusable(app_config.settings):
            return
        previous_mode = app_config.settings.upstream_transport_mode
        app_config.settings.upstream_transport_mode = UpstreamMode.AUTO
        log_buffer.log(
            'Proxy',
            f'Reset upstream transport from {previous_mode} to auto after '
            '10 seconds without a usable proxy address',
        )
        if proxy_master.is_running:

            def _restart_proxy() -> None:
                proxy_master.stop()
                proxy_master.start()

            run_in_thread(_restart_proxy)()

    QTimer.singleShot(10_000, _revert_unusable_manual_upstream)

    def _handle_proxy_features_start_failure(reason: str) -> None:
        disable_proxy_features_after_start_failure(app_config, tray_ref.get('tray'), reason)

    proxy_error_invoker.disable_proxy_features.connect(_handle_proxy_features_start_failure)

    def _notify_helper_lost() -> None:
        tray = tray_ref.get('tray')
        if tray is not None:
            tray.notify_helper_lost()

    proxy_error_invoker.helper_lost.connect(_notify_helper_lost)

    def _on_proxy_start_error(code: ProxyStartError, details: dict[str, object]) -> None:
        if code == ProxyStartError.MACOS_HELPER_LOST:
            proxy_error_invoker.helper_lost.emit()
            return
        if code == ProxyStartError.UPSTREAM_CONNECT_FAILED:
            if sys.platform == 'win32':
                proxy_error_invoker.show_proxy_error.emit(code, dict(details))
            return
        if code == ProxyStartError.LINUX_HOSTS_READ_ONLY:
            proxy_error_invoker.show_proxy_error.emit(code, dict(details))
            return
        if code == ProxyStartError.LINUX_HELPER_UNAVAILABLE:
            proxy_error_invoker.disable_proxy_features.emit(
                tr('app.linux_proxy_helper.start_denied')
            )
            return
        if code == ProxyStartError.TLS_SELF_TEST_FAILED:
            proxy_error_invoker.show_proxy_error.emit(code, dict(details))
            return
        if code not in {
            ProxyStartError.PORT_BIND_FAILED,
            ProxyStartError.HOSTS_WRITE_EXHAUSTED,
            ProxyStartError.HOSTS_ENTRIES_WOULD_EXCEED_LIMIT,
            ProxyStartError.HOSTS_FILE_TOO_LARGE,
            ProxyStartError.HOSTS_FILE_REPAIR_FAILED,
            ProxyStartError.MACOS_CA_PATCH_FAILED,
            ProxyStartError.ROBLOX_CA_PATCH_FAILED,
            ProxyStartError.MACOS_CA_TRUST_FAILED,
            ProxyStartError.MACOS_RELAY_FAILED,
        }:
            return
        proxy_error_invoker.show_proxy_error.emit(code, dict(details))

    # Initialize proxy master
    proxy_master = ProxyMaster(
        app_config.settings,
        ReplacementIndex(app_config.profiles),
        on_proxy_start_error=_on_proxy_start_error,
        settings_file=app_config.file,
        runtime=runtime,
    )
    # The spoofer survives proxy stop/start; only release identity and
    # advertised local-image URLs when the application actually exits
    app.aboutToQuit.connect(proxy_master.profile_picture_spoofer.shutdown)
    proxy_error_invoker.retry_proxy.connect(proxy_master.start)

    # Initialize modification manager (pass cache_scraper for asset-id resolution)
    mod_manager = ModificationManager(
        cache_scraper=getattr(proxy_master, 'cache_scraper', None),
        read_only_lock_enabled=app_config.settings.lock_roblox_files_read_only,
    )
    if not app_config.settings.lock_roblox_files_read_only:
        if not app_config.state.read_only_lock_migration_v1_complete:
            # Never change Roblox's CA bundle (including its mode) on native macOS
            if sys.platform != 'darwin':
                mod_manager.clear_managed_file_read_only(
                    (roblox_dir / 'ssl' / 'cacert.pem' for roblox_dir in mod_manager.roblox_dirs),
                    clear_untracked=True,
                )
            app_config.state.read_only_lock_migration_v1_complete = True
        else:
            # Exact original modes persisted by the new opt-in guard survive a
            # crash and can be restored without changing unrelated files
            mod_manager.clear_managed_file_read_only(clear_untracked=False)

    # Lock or unlock the managed files whenever the setting changes, from any window
    def _apply_read_only_lock() -> None:
        mod_manager.set_read_only_lock_enabled(app_config.settings.lock_roblox_files_read_only)

    app_config.settings.follow(app, 'lock_roblox_files_read_only', slot=_apply_read_only_lock)

    macos_bootstrapper_bridge = None
    if sys.platform == 'darwin':
        macos_bootstrapper_bridge = MacBootstrapperBridge(
            mod_manager,
            app,
            custom_fflag_seed=lambda: proxy_master.prime_custom_fflag_cache(allow_running=True),
            custom_fflag_prepare=proxy_master.prepare_custom_fflags_for_player_launch,
        )
        app.aboutToQuit.connect(macos_bootstrapper_bridge.stop)

    def _refresh_managed_read_only_guard() -> None:
        try:
            if app_config.settings.lock_roblox_files_read_only:
                call_compatibility_boundary(mod_manager.protect_managed_files)
        except CompatibilityBoundaryError as wrapped:
            log_buffer.log(
                'Modifications',
                f'Read-only guard refresh failed: {wrapped.cause}',
            )

    # Re-apply saved modifications on launch so the GUI state and Roblox files stay in sync
    run_in_thread(mod_manager.reapply_all)()

    # Older versions saved logins with the Proxy tab's traffic
    run_in_thread(TRAFFIC_FILE.remove_old_sign_ins)(
        keep_rows=app_config.settings.proxy_traffic_preserve
    )

    # Shutdown guards
    def _restore_system() -> None:
        """Undo what Fleasion changed outside its own files, which is safe to do again."""
        with contextlib.suppress(NameError, AttributeError):
            env_lifecycle.cancel()
        restore_system(proxy_master, mod_manager)

    # Graceful Windows shutdown / log-off: Qt fires commitDataRequest before
    # the session ends, giving us a chance to clean up the hosts file
    def _on_commit_data(_session: QSessionManager) -> None:
        _restore_system()

    app.commitDataRequest.connect(_on_commit_data)

    # Normal Python exit (sys.exit, end of main): last-resort fallback so
    # the hosts file is cleaned up even if the tray Exit path was bypassed
    atexit.register(proxy_master.stop)
    atexit.register(unlock_modifications, mod_manager)
    atexit.register(restore_modifications, mod_manager)

    # Check for updates in the background
    start_update_check()

    startup_tasks = StartupTasks(
        app_config,
        autostart=should_sync_autostart_on_launch(app_config.settings.run_on_boot),
        parent=app,
    )
    app.aboutToQuit.connect(startup_tasks.shutdown)
    atexit.register(startup_tasks.shutdown)

    # Start proxy only if enabled and we have admin rights
    if (
        start_proxy
        and app_config.settings.proxy_features_enabled
        and app_config.settings.proxy_mode is ProxyMode.ENV
        and not show_env_proxy_stale_hosts_dialog()
    ):
        start_proxy = False
        log_buffer.log(
            'Proxy',
            'Proxy startup cancelled because old entries in a large hosts file were not removed',
        )

    if start_proxy:
        proxy_master.start()
        _refresh_managed_read_only_guard()
    elif (
        sys.platform == 'darwin'
        and macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE
        and not app_config.settings.macos_rosemary_enabled
    ):
        log_buffer.log('Proxy', 'Proxy awaits a Fleasion-managed Rosemary launch')
    elif not app_config.settings.proxy_features_enabled:
        log_buffer.log('Proxy', 'Proxy features disabled in settings: proxy not started')
    elif sys.platform == 'darwin':
        log_buffer.log('Proxy', 'Waiting for the macOS proxy helper before starting interception')
    else:
        log_buffer.log('Proxy', 'Read-only mode: proxy not started (no admin rights)')

    if (
        sys.platform == 'win32'
        and start_proxy
        and app_config.settings.proxy_mode is ProxyMode.ENV
        and app_config.settings.proxy_features_enabled
    ):
        arm_windows_gdk_env_proxy_when_ready(proxy_master)

    if sys.platform == 'win32' and args.preserve_env_proxy_player:
        platform_windows.env_proxy_players.adopt(args.env_proxy_player_pid)
    env_lifecycle = create_env_proxy_lifecycle(
        app_config, proxy_master, adopted_player=args.preserve_env_proxy_player
    )
    atexit.register(env_lifecycle.cancel)

    # Setup Roblox exit monitor for auto cache deletion (before tray to pass to it)
    roblox_monitor = RobloxExitMonitor(app_config, proxy_master, mod_manager, env_lifecycle)
    app.aboutToQuit.connect(roblox_monitor.stop)
    if sys.platform == 'darwin' and macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
        app.aboutToQuit.connect(
            lambda: shutdown_active_session(
                terminate=app_config.settings.close_env_proxy_roblox_on_exit
            )
        )

    # Create system tray
    tray = SystemTray(app, app_config, proxy_master, mod_manager, roblox_monitor)
    tray_ref['tray'] = tray
    if (
        sys.platform.startswith('linux')
        and proxy_master.is_running
        and app_config.settings.proxy_mode is ProxyMode.ENV
    ):
        # Client detection spawns flatpak, so keep it off the GUI thread
        @run_in_thread
        def _check_initial_yama_scope() -> None:
            selection = platform_linux.get_selected_linux_client_installation()
            scope = read_ptrace_scope()
            if (
                selection is not None
                and selection.client.runtime is LinuxClientRuntime.ROSEMARY
                and scope is not None
                and scope > 0
            ):
                # Queued onto the GUI thread, which owns the invoker
                yama_warning_invoker.show_warning.emit(scope, 'startup')

        _check_initial_yama_scope()
    single_instance_state.tray = tray
    app.aboutToQuit.connect(tray.cleanup_tray_icon)
    single_instance_control_server = start_single_instance_control_server(app, tray)
    single_instance_state.control_server = single_instance_control_server

    if sys.platform == 'darwin':
        macos_menu_bridge = MacOSMenuBridge(app, tray)
        tray.set_macos_menu_bridge(macos_menu_bridge)
        app.aboutToQuit.connect(macos_menu_bridge.stop)
        macos_menu_bridge.start()

    if env_proxy_migration_pending and roblox_monitor.is_player_running():
        # Do not interpret a pre-existing Player as a fresh Env Proxy launch
        roblox_monitor.mark_player_running_at_startup()

    def _handle_roblox_uri_event(target: str) -> None:
        run_in_thread(launch_roblox_uri_for_instance)(tray, target)

    roblox_url_event_filter.roblox_uri_received.connect(_handle_roblox_uri_event)
    roblox_url_event_filter.start()
    if pending_roblox_uri:

        def _launch_pending_roblox_uri(target: str = pending_roblox_uri) -> None:
            run_in_thread(launch_roblox_uri_for_instance)(tray, target)

        QTimer.singleShot(0, _launch_pending_roblox_uri)
    log_buffer.log('App', f'Persistent log file: {LOG_FILE}')

    def _check_roblox_permission_failures() -> None:
        if windows_tcp.take_prompt():
            proxy_error_invoker.offer_tcp_repair()
        warning = take_warning()
        if warning is not None:
            path, restart_failed = warning
            if show_player_warning(path, restart_failed=restart_failed) and tray.restart_fleasion(
                as_admin=True
            ):
                return
        denied_dirs = mod_manager.take_permission_denied_dirs()
        if denied_dirs:
            show_roblox_permission_failure(visible_parent_widget(), denied_dirs, mod_manager)
        QTimer.singleShot(500, _check_roblox_permission_failures)

    if sys.platform == 'win32':
        QTimer.singleShot(500, _check_roblox_permission_failures)

    if sys.platform.startswith('linux'):
        launch_wrappers = LaunchWrapperUpdates(app_config.settings, tray.notify_reopen_launcher)
        launch_wrapper_timer = QTimer(app)
        launch_wrapper_timer.timeout.connect(launch_wrappers.apply)
        launch_wrapper_timer.start(1000)

    admin_prompt_shown = False

    def _request_admin_once() -> None:
        nonlocal admin_prompt_shown
        if admin_prompt_shown or is_admin():
            return
        admin_prompt_shown = True

        gate = QDialog(None)
        gate.setModal(True)
        gate.setWindowTitle(tr('app.administrator_permission_required'))
        gate.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        gate_layout = QVBoxLayout(gate)
        if sys.platform == 'darwin':
            gate_text = tr('app.admin_gate.macos')
        else:
            gate_text = tr('app.admin_gate.windows')
        gate_label = QLabel(gate_text)
        gate_label.setWordWrap(True)
        gate_layout.addWidget(gate_label)
        gate.show()
        gate.raise_()
        gate.activateWindow()
        QApplication.processEvents()

        log_buffer.log('UAC', 'Requesting administrator relaunch from GUI startup path')

        # Onboarding choices must reach the file the elevated copy reads
        app_config.file.save()
        if relaunch_as_admin(parent_hwnd=window_handle(gate)):
            gate.close()
            sys.exit(0)

        gate.close()
        show_admin_required_dialog()

    if admin_prompt_needed:
        _request_admin_once()

    def _install_macos_helper_and_start_proxy() -> None:
        if (
            sys.platform != 'darwin'
            or not app_config.settings.proxy_features_enabled
            or proxy_master.is_running
        ):
            return

        if macos_proxy_helper.helper_is_ready():
            proxy_master.start()
            _refresh_managed_read_only_guard()
            return
        if suppress_dashboard:
            log_buffer.log(
                'ProxyHelper',
                'Autostart launch skipped helper installation prompt; open Fleasion normally to install it',
            )
            return

        prompt = QMessageBox(visible_parent_widget())
        prompt.setWindowTitle(tr('app.install_proxy_helper'))
        prompt.setIcon(QMessageBox.Icon.Information)
        prompt.setText(tr('app.install_the_fleasion_macos_proxy_helper'))
        prompt.setInformativeText(tr('app.macos_requires_a_small_root_service_to'))
        install_button = prompt.addButton(
            tr('app.install_helper'), QMessageBox.ButtonRole.AcceptRole
        )
        cancel_button = prompt.addButton(tr('app.not_now'), QMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(install_button)
        prompt.exec()
        if prompt.clickedButton() == cancel_button:
            log_buffer.log('ProxyHelper', 'macOS proxy helper installation postponed')
            return

        ok, detail = macos_proxy_helper.install_helper()
        if ok:
            proxy_master.start()
            _refresh_managed_read_only_guard()
            return

        log_buffer.log('ProxyHelper', f'macOS proxy helper installation failed: {detail}')
        QMessageBox.warning(
            visible_parent_widget(),
            tr('app.fleasion_proxy_helper_installation_failed'),
            tr('app.fleasion_could_not_install_or_start_the', value0=detail),
        )

    if (
        sys.platform == 'darwin'
        and app_config.settings.proxy_features_enabled
        and app_config.settings.macos_rosemary_enabled
        and app_config.settings.proxy_mode is ProxyMode.HOSTS
        and not macos_proxy_helper.helper_is_ready()
    ):
        # Provisioning the helper is safe at startup; installing global
        # /etc/hosts routes is deferred until Fleasion launches Rosemary
        _install_macos_helper_and_start_proxy()

    if restart_handoff is not None:
        restart_handoff_token, restart_handoff_parent_pid = restart_handoff

        def restart_cancelled() -> bool:
            return restart_abort_requested(
                restart_handoff_token,
                restart_handoff_parent_pid,
            )

        replacement_ready = single_instance_control_server is not None
        if not replacement_ready:
            log_buffer.log(
                'Restart',
                'Replacement could not claim the single-instance control endpoint',
            )
        if replacement_ready and app_config.settings.proxy_features_enabled:
            if sys.platform == 'darwin' and app_config.settings.proxy_mode is ProxyMode.HOSTS:
                replacement_ready = macos_proxy_helper.helper_is_ready()
            elif app_config.settings.proxy_mode is ProxyMode.ENV:
                replacement_ready = proxy_master.wait_for_env_proxy_ready(
                    timeout=30.0,
                    cancelled=restart_cancelled,
                )
            else:
                replacement_ready = proxy_master.wait_for_hosts_proxy_ready(
                    timeout=30.0,
                    cancelled=restart_cancelled,
                )
        if replacement_ready and restart_cancelled():
            replacement_ready = False
        if not replacement_ready:
            log_buffer.log(
                'Restart',
                'Replacement did not establish the configured proxy before final handoff',
            )
            try:
                call_compatibility_boundary(proxy_master.stop)
            except CompatibilityBoundaryError as wrapped:
                log_buffer.log(
                    'Restart',
                    f'Replacement proxy cleanup failed: {wrapped.cause}',
                )
            if single_instance_control_server is not None:
                single_instance_control_server.close()
                QLocalServer.removeServer(_SINGLE_INSTANCE_CONTROL_SERVER)
            if (shared_memory := single_instance_state.shared_memory) is not None:
                shared_memory.detach()
            sys.exit(1)
        if not publish_restart_handoff(restart_handoff_token):
            sys.exit(1)

    def _startup_checks_completed() -> None:
        if startup_tasks.stopping:
            return
        if not report_linux_gui_dependencies(startup_tasks.missing_packages):
            tray.exit_app()
            return
        if startup_tasks.autostart_failed:
            show_run_on_boot_failure(visible_parent_widget(), app_config.settings.proxy_mode)
        if startup_tasks.desktop_failed:
            show_desktop_integration_failure(visible_parent_widget())
        starts_hosts_mode = start_proxy and app_config.settings.proxy_mode is ProxyMode.HOSTS
        if sys.platform.startswith('linux') and not starts_hosts_mode:
            # Hosts mode updates the helper itself when it starts
            offer_linux_helper_update()
        if startup_tasks.roblox_found:
            return
        top = QApplication.topLevelWidgets()
        parent = next((w for w in top if w.isVisible()), None)
        on_top = any(
            w.isVisible() and bool(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            for w in top
        )
        no_roblox_msg = QMessageBox(parent)
        if on_top:
            no_roblox_msg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        no_roblox_msg.setWindowTitle(tr('app.roblox_not_found'))
        no_roblox_msg.setIcon(QMessageBox.Icon.Warning)
        no_roblox_msg.setText(tr('app.roblox_does_not_appear_to_be_installed'))
        no_roblox_msg.setInformativeText(tr('app.fleasion_could_not_find_any_roblox_installations'))
        no_roblox_msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        no_roblox_msg.exec()

    startup_tasks.completed.connect(_startup_checks_completed)

    # Setup periodic status update
    status_timer = QTimer()
    status_timer.timeout.connect(tray.update_status)
    status_timer.start(1000)  # Update every second

    # Setup Roblox check timer
    roblox_check_timer = QTimer()
    roblox_check_timer.timeout.connect(roblox_monitor.check_roblox_status)
    roblox_check_timer.start(500)  # Check every 0.5 seconds

    managed_read_only_timer = QTimer()
    managed_read_only_timer.timeout.connect(_refresh_managed_read_only_guard)
    managed_read_only_timer.start(1000)
    QTimer.singleShot(250, _refresh_managed_read_only_guard)
    QTimer.singleShot(1500, _refresh_managed_read_only_guard)

    if startup_options is not None:
        complete_first_time_setup(app_config, startup_options)
        tray.show_replacer_config()
    elif not suppress_dashboard and app_config.settings.open_dashboard_on_launch:
        # Open dashboard on launch if enabled (suppressed when started by autostart task)
        tray.show_replacer_config()

    if sys.platform == 'darwin':
        # Wait out the activation that comes with launching, so a launch that
        # should stay in the menu bar (autostart, dashboard-on-launch off) does
        QTimer.singleShot(REOPEN_ARM_DELAY_MS, lambda: install_macos_reopen_handler(app, tray))

    if tray.dashboard_window is not None:
        tray.dashboard_window.first_painted.connect(startup_tasks.start)
    else:
        QTimer.singleShot(0, startup_tasks.start)

    schedule_startup_auth_check(app_config, tray, app)

    if sys.platform == 'darwin' and not macos_rosemary_gate.MACOS_ROSEMARY_AVAILABLE:
        QTimer.singleShot(
            0,
            lambda: QMessageBox.information(
                visible_parent_widget(),
                tr('app.macos_proxy_unavailable.title'),
                tr('app.macos_proxy_unavailable.message'),
            ),
        )
    elif (
        sys.platform == 'darwin'
        and not suppress_dashboard
        and not app_config.state.macos_rosemary_notice_shown
    ):

        def _show_macos_rosemary_notice() -> None:
            if QApplication.activeModalWidget() is not None:
                QTimer.singleShot(250, _show_macos_rosemary_notice)
                return

            show_macos_rosemary_notice(app_config.state, visible_parent_widget())

        QTimer.singleShot(3500, _show_macos_rosemary_notice)

    # Check optional Rosemary updates once on normal macOS startup, never at Roblox launch
    if sys.platform == 'darwin' and not suppress_dashboard:
        start_rosemary_update_check(app)

    # Python waits for worker threads before it runs the atexit handlers, which a
    # slow download or a blocked audio device would hold up. Connected last, so
    # everything that uses the proxy or the modifications has stopped by then
    app.aboutToQuit.connect(_restore_system)

    # This launch has acted on them all, so a later relaunch must not
    consume_launch_requests()

    # Run application
    sys.exit(app.exec())
