from __future__ import annotations

import ctypes
import sys

# Qt's native Windows dialogs require the GUI thread to use a single-threaded
# COM apartment.  pywinauto defaults the importing thread to MTA, so select STA
# before importing AppContext/MainWindow and their WeChat automation modules.
if sys.platform == "win32":
    sys.coinit_flags = 2  # COINIT_APARTMENTTHREADED

import win32api
import win32event
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from ..app_context import AppContext
from ..desktop_instance import (
    instance_mutex_name,
    shutdown_event_name,
    shutdown_requested,
)
from ..version import APP_NAME, VERSION
from ..lifecycle import days_until_expiry, ensure_install_id, is_build_expired
from ..maintenance import apply_cleanup, plan_cleanup
from .main_window import MainWindow
from .overlay import SendOverlay
from .send_controller import SendController
from .setup_wizard import SetupWizard
from .theme import PRIMARY_COLOR, apply_app_theme


def _icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(PRIMARY_COLOR))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(4, 4, 56, 56)
    painter.setPen(QColor("white"))
    font = painter.font()
    font.setPixelSize(32)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignCenter, "星")
    painter.end()
    return QIcon(pixmap)


def _exit_application(
    app: QApplication,
    window: MainWindow,
    tray: QSystemTrayIcon,
    overlay: SendOverlay,
    send_controller: SendController,
) -> None:
    """Immediately remove the UI, then best-effort stop background monitoring."""
    tray.hide()
    overlay.hide()
    window.hide()
    try:
        shutdown_window = getattr(window, "shutdown_background_tasks", None)
        if callable(shutdown_window):
            shutdown_window()
    finally:
        try:
            send_controller.stop()
        finally:
            app.quit()


def run_application() -> int:
    mutex = win32event.CreateMutex(None, False, instance_mutex_name())
    if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return 2
    shutdown_event = win32event.CreateEvent(None, True, False, shutdown_event_name())
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("XingqiuForwarder.Desktop")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(_icon())
    apply_app_theme(app)

    context = AppContext.create()
    ensure_install_id(context.storage)
    expired = is_build_expired()
    if expired:
        context.storage.set_setting("monitor_enabled", False)
    overlay = SendOverlay()
    send_controller = SendController(context, overlay)
    window = MainWindow(context, send_controller)
    overlay.set_anchor(window)

    tray = QSystemTrayIcon(_icon(), app)
    menu = QMenu()
    open_action = QAction("打开星球转发助手", menu)
    pause_action = QAction("暂停监控", menu)

    def pause() -> None:
        if context.storage.get_setting("monitor_enabled", False):
            context.storage.set_setting("monitor_enabled", False)
            window.refresh_all()
        else:
            window._toggle_monitor()

    pause_action.triggered.connect(pause)
    exit_action = QAction("退出", menu)

    exiting = False

    def exit_application() -> None:
        nonlocal exiting
        if exiting:
            return
        exiting = True
        exit_action.setEnabled(False)
        _exit_application(app, window, tray, overlay, send_controller)

    exit_action.triggered.connect(exit_application)
    about_action = QAction("关于星球转发助手", menu)
    about_action.triggered.connect(window._show_about)
    menu.addAction(open_action)
    menu.addAction(pause_action)
    menu.addAction(about_action)
    menu.addSeparator()
    menu.addAction(exit_action)

    def update_tray_menu() -> None:
        enabled = bool(context.storage.get_setting("monitor_enabled", False))
        pause_action.setText("暂停监控" if enabled else "开始监控")

    menu.aboutToShow.connect(update_tray_menu)
    tray.setContextMenu(menu)

    shutdown_timer = QTimer(app)
    shutdown_timer.setInterval(250)
    shutdown_timer.timeout.connect(
        lambda: exit_application() if shutdown_requested(shutdown_event) else None
    )
    shutdown_timer.start()

    def show_window() -> None:
        window.show()
        window.raise_()
        window.activateWindow()

    open_action.triggered.connect(show_window)
    tray.activated.connect(lambda reason: show_window() if reason == QSystemTrayIcon.DoubleClick else None)
    tray.show()
    window.show()
    if not context.storage.get_setting("onboarding_accepted", False):
        wizard = SetupWizard(window)
        if wizard.exec() != SetupWizard.Accepted:
            exit_application()
            return 0
        context.storage.set_setting("onboarding_accepted", True)
        context.storage.set_setting("onboarding_version", 2)
        context.storage.set_setting("onboarding_completed", False)
        window.tabs.setCurrentIndex(0)
        window.refresh_all()
    elif not context.storage.get_setting("onboarding_version", 0):
        context.storage.set_setting("onboarding_version", 1)
        configured = all(
            context.storage.get_setting(key)
            for key in ("planet_id", "planet_name", "owner_id", "owner_name")
        ) and bool(context.storage.list_target_groups())
        context.storage.set_setting("onboarding_completed", configured)
    remaining = days_until_expiry()
    if expired:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.critical(window, "测试版本已到期", "监控和自动发送已停用；发送记录仍可查看。请安装新版。")
    elif remaining <= 7:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.warning(window, "测试版本即将到期", f"当前测试版本将在 {remaining} 天后到期，请联系开发者更新。")
    cleanup = plan_cleanup(context.storage, context.paths)
    if cleanup.needed:
        from PySide6.QtWidgets import QMessageBox

        megabytes = max(1, round(cleanup.bytes_to_reclaim / 1024 / 1024))
        answer = QMessageBox.question(
            window,
            "清理旧发送记录",
            f"有 {len(cleanup.post_ids)} 条最旧的已完成记录超过保留规则，预计释放 {megabytes} MB。\n\n"
            "只清理已完成记录，不影响待发送或待确认任务。现在清理吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer == QMessageBox.Yes:
            apply_cleanup(context.storage, context.paths, cleanup)
            window.refresh_all()
    send_controller.start()
    try:
        exit_code = app.exec()
    finally:
        shutdown_timer.stop()
        win32api.CloseHandle(shutdown_event)
        win32api.CloseHandle(mutex)
    return exit_code
