from __future__ import annotations

import ctypes
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..app_context import AppContext
from ..article_cache import OwnerPostsResult, load_owner_posts_cache
from ..browser import BrowserMembershipRequired, ExtractedPost, KnowledgePlanetBrowser
from ..diagnostics import export_diagnostics
from ..models import (
    DeliveryState,
    PostPayload,
    PostState,
    TargetType,
    ValidationStatus,
)
from ..pipeline import DetectionPipeline, ManualPostPreparation
from ..scheduler import WindowsTaskScheduler
from ..route_config import read_routes_csv
from ..target_group_config import (
    TARGET_GROUPS_FILENAME,
    TargetGroupConfigError,
    default_target_group_folder,
    read_target_group_file,
    write_target_group_folder,
)
from ..version import APP_NAME, BUILD_EXPIRES_ON, VERSION
from ..zsxq_cli import is_skill_permission_error
from .browser_workers import BrowserLoginThread, UnifiedLoginResult, UnifiedLoginThread
from .manual_send_worker import ManualLatestThread
from .owner_posts_worker import OwnerPostsThread
from .send_controller import SendController
from .setup_workers import GroupImportThread, GroupValidationThread, PlanetListThread
from .theme import APP_STYLESHEET, set_status_tone, status_tone


class MainWindow(QWidget):
    exit_requested = Signal()

    def __init__(self, context: AppContext, send_controller: SendController) -> None:
        super().__init__()
        self.context = context
        self.send_controller = send_controller
        self.unified_login_thread: UnifiedLoginThread | None = None
        self.browser_login_thread: BrowserLoginThread | None = None
        self.manual_latest_thread: ManualLatestThread | None = None
        self.owner_posts_thread: OwnerPostsThread | None = None
        self.planet_list_thread: PlanetListThread | None = None
        self.group_validation_thread: GroupValidationThread | None = None
        self.group_import_thread: GroupImportThread | None = None
        self.group_import_outcome = ""
        self.owner_posts: dict[str, ExtractedPost] = {}
        self.monitor_start_pending = False
        self.manual_send_pending = False
        self.manual_pending_topic_id: str | None = None
        self.force_web_relogin_pending = False
        self.account_switch_pending = False
        self.planet_list_load_failed = False
        self.manual_preview_only = False
        self.pending_route_planet_id = ""
        self.pending_existing_route_id = ""
        self.available_planets: dict[str, tuple[str, str, str]] = {}
        self.account_switch_previous_user_id = ""
        self.account_switch_previous_user_name = ""
        self.planet_list_timeout = QTimer(self)
        self.planet_list_timeout.setSingleShot(True)
        self.planet_list_timeout.setInterval(45_000)
        self.planet_list_timeout.timeout.connect(self._planet_list_timed_out)
        self.group_validation_timeout = QTimer(self)
        self.group_validation_timeout.setSingleShot(True)
        self.group_validation_timeout.setInterval(45_000)
        self.group_validation_timeout.timeout.connect(self._group_validation_timed_out)
        self.group_import_timeout = QTimer(self)
        self.group_import_timeout.setSingleShot(True)
        self.group_import_timeout.setInterval(120_000)
        self.group_import_timeout.timeout.connect(self._group_import_timed_out)
        self.setWindowTitle("星球转发助手")
        self.setObjectName("appShell")
        self.setMinimumSize(780, 600)
        self.resize(1040, 700)
        self.setStyleSheet(APP_STYLESHEET)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 14)
        root.setSpacing(14)
        header = QHBoxLayout()
        header.setSpacing(12)
        brand = QLabel("星")
        brand.setObjectName("brandMark")
        brand.setAlignment(Qt.AlignCenter)
        brand.setAccessibleName("星球转发助手")
        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel("星球转发助手")
        title.setObjectName("appTitle")
        subtitle = QLabel("自动监测多个星主更新，并安全转发到微信群或个人")
        subtitle.setObjectName("appSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        self.status = QLabel("已暂停")
        self.status.setObjectName("statusChip")
        self.status.setAlignment(Qt.AlignCenter)
        set_status_tone(self.status, "warning")
        header.addWidget(brand)
        header.addLayout(titles)
        header.addStretch()
        header.addWidget(self.status)
        root.addLayout(header)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._dashboard_tab(), "运行状态")
        self.tabs.addTab(self._knowledge_tab(), "知识星球")
        self.tabs.addTab(self._groups_tab(), "转发规则")
        self.tabs.addTab(self._records_tab(), "发送记录")
        self.tabs.addTab(self._settings_tab(), "设置")
        for index in range(self.tabs.count()):
            self.tabs.setTabToolTip(index, f"快捷键 Ctrl+{index + 1}")
        root.addWidget(self.tabs)
        tray_hint = QLabel("关闭窗口后应用仍在系统托盘运行，可从托盘菜单重新打开或退出。")
        tray_hint.setObjectName("hintText")
        root.addWidget(tray_hint)

        self._shortcuts: list[QShortcut] = []
        refresh_shortcut = QShortcut(QKeySequence("Ctrl+R"), self)
        refresh_shortcut.activated.connect(self.refresh_all)
        self._shortcuts.append(refresh_shortcut)
        for index in range(self.tabs.count()):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda selected=index: self.tabs.setCurrentIndex(selected))
            self._shortcuts.append(shortcut)
        self.tabs.currentChanged.connect(self._tab_changed)

        self.send_controller.status_changed.connect(self._set_status)
        self.send_controller.records_changed.connect(self.refresh_all)
        self.send_controller.focus_requested.connect(self._activate_main_window)
        self.send_controller.real_send_confirmation_required.connect(
            self._confirm_first_real_send
        )
        self.send_controller.overlay.details_requested.connect(self._show_overlay_detail)
        self._sync_default_group_config(only_if_missing=True)
        self.refresh_all()
        self.health_refresh_timer = QTimer(self)
        self.health_refresh_timer.setInterval(10_000)
        self.health_refresh_timer.timeout.connect(self._refresh_health)
        self.health_refresh_timer.start()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()

    def shutdown_background_tasks(self, timeout_ms: int = 10_000) -> None:
        """Stop window-owned workers before QApplication destroys their QThreads."""
        for timer in (
            self.health_refresh_timer,
            self.planet_list_timeout,
            self.group_validation_timeout,
            self.group_import_timeout,
        ):
            timer.stop()
        names = (
            "unified_login_thread",
            "browser_login_thread",
            "manual_latest_thread",
            "owner_posts_thread",
            "planet_list_thread",
            "group_validation_thread",
            "group_import_thread",
        )
        threads = [getattr(self, name, None) for name in names]
        running = [thread for thread in threads if thread is not None and thread.isRunning()]
        for thread in running:
            thread.requestInterruption()
        deadline = time.monotonic() + max(0, timeout_ms) / 1000
        for thread in running:
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if thread.wait(remaining_ms):
                continue
            # Terminal shutdown fallback: leaving a live QThread to Qt's object
            # destruction aborts the whole process and can leave SQLite WAL files dirty.
            thread.terminate()
            thread.wait(2_000)

    @staticmethod
    def _page_heading(title: str, subtitle: str) -> QVBoxLayout:
        heading = QVBoxLayout()
        heading.setSpacing(3)
        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("pageSubtitle")
        subtitle_label.setWordWrap(True)
        heading.addWidget(title_label)
        heading.addWidget(subtitle_label)
        return heading

    @staticmethod
    def _card() -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("sectionCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        return frame, layout

    @staticmethod
    def _summary_card(label: str) -> tuple[QFrame, QLabel]:
        frame = QFrame()
        frame.setObjectName("summaryCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 13, 16, 14)
        layout.setSpacing(4)
        label_widget = QLabel(label)
        label_widget.setObjectName("summaryLabel")
        value = QLabel("尚未配置")
        value.setObjectName("summaryValue")
        value.setWordWrap(True)
        layout.addWidget(label_widget)
        layout.addWidget(value)
        return frame, value

    @staticmethod
    def _empty_state(title: str, description: str) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.addStretch()
        title_label = QLabel(title)
        title_label.setObjectName("emptyTitle")
        title_label.setAlignment(Qt.AlignCenter)
        description_label = QLabel(description)
        description_label.setObjectName("emptyDescription")
        description_label.setAlignment(Qt.AlignCenter)
        description_label.setWordWrap(True)
        layout.addWidget(title_label)
        layout.addWidget(description_label)
        layout.addStretch()
        return widget

    def _dashboard_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 18, 0, 0)
        layout.setSpacing(14)
        layout.addLayout(self._page_heading("运行状态", "查看配置是否就绪，并控制监控或手动发送。"))

        hero = QFrame()
        hero.setObjectName("heroCard")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(20, 18, 20, 18)
        hero_layout.setSpacing(18)
        hero_copy = QVBoxLayout()
        hero_copy.setSpacing(5)
        self.hero_title = QLabel("监控已暂停")
        self.hero_title.setObjectName("sectionTitle")
        self.hero_description = QLabel("完成下方配置后，即可开始监控星主的新帖子。")
        self.hero_description.setObjectName("hintText")
        self.hero_description.setWordWrap(True)
        hero_copy.addWidget(self.hero_title)
        hero_copy.addWidget(self.hero_description)
        hero_layout.addLayout(hero_copy, 1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.monitor_button = QPushButton("开始监控")
        self.monitor_button.setObjectName("primaryButton")
        self.monitor_button.setToolTip("启动或暂停自动监控")
        self.monitor_button.clicked.connect(self._toggle_monitor)
        refresh = QPushButton("刷新状态")
        refresh.setToolTip("刷新配置和发送记录 (Ctrl+R)")
        refresh.clicked.connect(self.refresh_all)
        actions.addWidget(self.monitor_button)
        actions.addWidget(refresh)
        hero_layout.addLayout(actions)
        layout.addWidget(hero)

        summary = QHBoxLayout()
        summary.setSpacing(12)
        planet_card, self.planet_summary = self._summary_card("知识星球")
        owner_card, self.owner_summary = self._summary_card("监控星主")
        group_card, self.group_summary = self._summary_card("转发目标")
        summary.addWidget(planet_card, 1)
        summary.addWidget(owner_card, 1)
        summary.addWidget(group_card, 1)
        layout.addLayout(summary)

        health, health_layout = self._card()
        health_title = QLabel("运行健康度")
        health_title.setObjectName("sectionTitle")
        health_layout.addWidget(health_title)
        health_grid = QGridLayout()
        health_grid.setHorizontalSpacing(24)
        health_grid.setVerticalSpacing(8)
        health_items = (
            ("上次检测", "health_last_check"),
            ("下次快速检测", "health_next_check"),
            ("待发送", "health_pending"),
            ("需要处理", "health_attention"),
            ("最近发送", "health_recent_send"),
        )
        for index, (label, attribute) in enumerate(health_items):
            item = QVBoxLayout()
            item.setSpacing(2)
            label_widget = QLabel(label)
            label_widget.setObjectName("summaryLabel")
            value_widget = QLabel("—")
            value_widget.setObjectName("healthValue")
            value_widget.setWordWrap(True)
            setattr(self, attribute, value_widget)
            item.addWidget(label_widget)
            item.addWidget(value_widget)
            health_grid.addLayout(item, index // 3, index % 3)
        health_layout.addLayout(health_grid)
        layout.addWidget(health)

        readiness, readiness_layout = self._card()
        readiness_header = QHBoxLayout()
        readiness_title = QLabel("首次配置")
        readiness_title.setObjectName("sectionTitle")
        self.setup_progress = QLabel()
        self.setup_progress.setObjectName("inlineStatus")
        set_status_tone(self.setup_progress, "busy")
        self.setup_action_button = QPushButton("继续配置")
        self.setup_action_button.clicked.connect(self._open_next_setup_step)
        readiness_header.addWidget(readiness_title)
        readiness_header.addWidget(self.setup_progress)
        readiness_header.addStretch()
        readiness_header.addWidget(self.setup_action_button)
        self.readiness_label = QLabel()
        self.readiness_label.setWordWrap(True)
        self.readiness_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        readiness_layout.addLayout(readiness_header)
        readiness_layout.addWidget(self.readiness_label)
        layout.addWidget(readiness)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        return scroll

    def _knowledge_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 18, 0, 0)
        layout.setSpacing(14)
        layout.addLayout(self._page_heading("知识星球", "一次完成账号授权，并选择需要监控的星球。"))

        account_group, account_layout = self._card()
        account_row = QHBoxLayout()
        self.account_status = QLabel("尚未检查")
        self.account_status.setObjectName("inlineStatus")
        set_status_tone(self.account_status, "neutral")
        self.account_button = QPushButton("登录知识星球")
        self.account_button.setObjectName("primaryButton")
        self.account_button.setToolTip("在专用浏览器中登录并完成授权")
        self.account_button.clicked.connect(lambda: self._start_unified_login())
        self.switch_account_button = QPushButton("切换账号")
        self.switch_account_button.setToolTip("退出当前知识星球授权，并用另一个账号重新登录")
        self.switch_account_button.clicked.connect(self._start_account_switch)
        self.switch_account_button.hide()
        account_title = QLabel("账号与授权")
        account_title.setObjectName("sectionTitle")
        account_row.addWidget(account_title)
        account_row.addWidget(self.account_status)
        account_row.addStretch()
        account_row.addWidget(self.switch_account_button)
        account_row.addWidget(self.account_button)
        self.account_hint = QLabel(
            "只需登录一次；应用会在同一个专用浏览器中继续完成知识星球授权，通常只需再点一次“同意”。"
        )
        self.account_hint.setWordWrap(True)
        self.account_hint.setObjectName("hintText")
        account_layout.addLayout(account_row)
        account_layout.addWidget(self.account_hint)
        layout.addWidget(account_group)

        planet_group, planet_layout = self._card()
        planet_title = QLabel("选择监控范围")
        planet_title.setObjectName("sectionTitle")
        planet_layout.addWidget(planet_title)
        row = QHBoxLayout()
        self.planet_combo = QComboBox()
        self.planet_combo.setAccessibleName("知识星球")
        self.planet_combo.setMinimumContentsLength(18)
        self.planet_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        has_saved_planet = bool(self.context.storage.get_setting("planet_id", ""))
        self.save_planet_button = QPushButton(
            "完整刷新文章" if has_saved_planet else "保存并加载文章"
        )
        self.save_planet_button.setObjectName("primaryButton")
        self.save_planet_button.setEnabled(has_saved_planet)
        self.save_planet_button.setToolTip(
            "保存新选择；当前星球未变化时，完整刷新文章列表"
        )
        self.save_planet_button.clicked.connect(self._save_planet)
        row.addWidget(self.planet_combo, 1)
        row.addWidget(self.save_planet_button)
        self.owner_detail = QLabel("选择星球后自动显示星主")
        self.owner_detail.setObjectName("hintText")
        self.owner_detail.setWordWrap(True)
        planet_layout.addLayout(row)
        planet_layout.addWidget(self.owner_detail)
        layout.addWidget(planet_group)

        articles_group, articles_layout = self._card()
        articles_header = QHBoxLayout()
        articles_title = QLabel("星主文章")
        articles_title.setObjectName("sectionTitle")
        self.article_status = QLabel("进入本页后先显示缓存，再自动检查新文章")
        self.article_status.setObjectName("hintText")
        articles_header.addWidget(articles_title)
        articles_header.addWidget(self.article_status)
        articles_header.addStretch()
        articles_layout.addLayout(articles_header)

        self.article_table = QTableWidget(0, 6)
        self.article_table.setAccessibleName("星主文章列表")
        self.article_table.setHorizontalHeaderLabels(
            ["知识星球", "星主", "发布时间", "预计发送时间", "目标数", "标题 / 状态"]
        )
        self.article_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.article_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.article_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.article_table.setAlternatingRowColors(True)
        self.article_table.verticalHeader().setVisible(False)
        for column in range(5):
            self.article_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeToContents
            )
        self.article_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.article_table.itemSelectionChanged.connect(self._update_article_actions)
        articles_layout.addWidget(self.article_table, 1)

        articles_footer = QHBoxLayout()
        articles_hint = QLabel("仅显示星主原贴；无标题时取正文首行。")
        articles_hint.setObjectName("hintText")
        articles_hint.setWordWrap(True)
        self.preview_selected_article_button = QPushButton("预览内容（可发送）")
        self.preview_selected_article_button.setEnabled(False)
        self.preview_selected_article_button.clicked.connect(self._preview_selected_article)
        articles_footer.addWidget(articles_hint)
        articles_footer.addStretch()
        articles_footer.addWidget(self.preview_selected_article_button)
        articles_layout.addLayout(articles_footer)
        layout.addWidget(articles_group, 1)
        return widget

    def _groups_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 18, 0, 0)
        layout.setSpacing(14)
        layout.addLayout(
            self._page_heading(
                "转发规则",
                "为不同知识星球配置对应的微信群或个人微信好友；名称必须在群和个人中全局唯一。",
            )
        )

        add_card, add_layout = self._card()
        add_title = QLabel("新增转发规则")
        add_title.setObjectName("sectionTitle")
        add_layout.addWidget(add_title)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.route_planet_combo = QComboBox()
        self.route_planet_combo.setAccessibleName("规则来源知识星球")
        self.route_planet_combo.setMinimumWidth(240)
        self.group_name = QLineEdit()
        self.group_name.setAccessibleName("微信群或好友完整名称")
        self.group_name.setPlaceholderText("输入完整群名、好友备注名或昵称")
        self.group_name.returnPressed.connect(self._add_route)
        self.add_group_button = QPushButton("保存并验证规则")
        self.add_group_button.setObjectName("primaryButton")
        self.add_group_button.clicked.connect(self._add_route)
        row.addWidget(self.route_planet_combo)
        row.addWidget(self.group_name, 1)
        row.addWidget(self.add_group_button)
        add_layout.addLayout(row)
        hint = QLabel(
            "验证会短暂切换微信窗口，但不会发送消息。群与个人同名、多个好友同名或重复规则都会被阻止。"
        )
        hint.setObjectName("hintText")
        hint.setWordWrap(True)
        add_layout.addWidget(hint)
        layout.addWidget(add_card)

        list_card, list_layout = self._card()
        list_header = QHBoxLayout()
        list_title = QLabel("规则清单")
        list_title.setObjectName("sectionTitle")
        self.group_count_label = QLabel("0 / 50")
        self.group_count_label.setObjectName("hintText")
        list_header.addWidget(list_title)
        list_header.addStretch()
        list_header.addWidget(self.group_count_label)
        list_layout.addLayout(list_header)

        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        file_title = QLabel("批量导入规则")
        file_title.setObjectName("summaryLabel")
        self.import_groups_button = QPushButton("导入 CSV")
        self.import_groups_button.setAccessibleName("导入转发规则 CSV")
        self.import_groups_button.clicked.connect(self._import_routes_csv)
        file_row.addWidget(file_title)
        file_row.addStretch()
        file_row.addWidget(self.import_groups_button)
        self.group_file_status = QLabel("规则修改后自动保存；CSV 仅用于批量导入。")
        self.group_file_status.setObjectName("hintText")
        self.group_file_status.setWordWrap(True)
        list_layout.addLayout(file_row)
        list_layout.addWidget(self.group_file_status)

        self.route_stack = QStackedWidget()
        self.route_stack.addWidget(
            self._empty_state(
                "还没有转发规则",
                "先在“知识星球”页保存监控星球，再在上方添加群或个人目标。",
            )
        )
        self.route_table = QTableWidget(0, 8)
        self.route_table.setAccessibleName("转发规则表")
        self.route_table.setHorizontalHeaderLabels(
            ["知识星球", "星主", "微信目标", "类型", "启用", "顺序", "验证", "重复"]
        )
        self.route_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.route_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.route_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.route_table.setAlternatingRowColors(True)
        self.route_table.verticalHeader().setVisible(False)
        route_header = self.route_table.horizontalHeader()
        route_header.setSectionResizeMode(0, QHeaderView.Stretch)
        route_header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        route_header.setSectionResizeMode(2, QHeaderView.Stretch)
        for column in range(3, 8):
            route_header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.route_table.itemSelectionChanged.connect(self._update_route_actions)
        self.route_stack.addWidget(self.route_table)
        list_layout.addWidget(self.route_stack, 1)

        # Legacy widgets stay alive for old TXT migration and upgrade compatibility,
        # but are no longer exposed as the primary 2.0 configuration UI.
        self.group_stack = QStackedWidget()
        self.group_list = QListWidget()
        self.group_list.setAccessibleName("旧版目标微信群列表")
        self.group_list.setDragDropMode(QAbstractItemView.InternalMove)
        self.group_list.model().rowsMoved.connect(self._save_group_order)
        self.group_list.currentRowChanged.connect(self._update_group_actions)
        self.group_stack.addWidget(QWidget())
        self.group_stack.addWidget(self.group_list)
        footer = QHBoxLayout()
        self.move_group_up_button = QPushButton("规则上移")
        self.move_group_up_button.setEnabled(False)
        self.move_group_up_button.clicked.connect(lambda: self._move_route(-1))
        self.move_group_down_button = QPushButton("规则下移")
        self.move_group_down_button.setEnabled(False)
        self.move_group_down_button.clicked.connect(lambda: self._move_route(1))
        self.toggle_route_button = QPushButton("启用选中规则")
        self.toggle_route_button.setEnabled(False)
        self.toggle_route_button.clicked.connect(self._toggle_selected_route)
        self.validate_route_button = QPushButton("重新验证")
        self.validate_route_button.setEnabled(False)
        self.validate_route_button.clicked.connect(self._revalidate_selected_route)
        self.remove_group_button = QPushButton("删除选中规则")
        self.remove_group_button.setObjectName("dangerButton")
        self.remove_group_button.setEnabled(False)
        self.remove_group_button.clicked.connect(self._remove_route)
        self.test_send_button = QPushButton("发送测试图")
        self.test_send_button.setToolTip("测试图只会发送到文件传输助手")
        self.test_send_button.clicked.connect(self._send_test_image)
        footer.addWidget(self.move_group_up_button)
        footer.addWidget(self.move_group_down_button)
        footer.addWidget(self.toggle_route_button)
        footer.addWidget(self.validate_route_button)
        footer.addWidget(self.remove_group_button)
        footer.addStretch()
        footer.addWidget(self.test_send_button)
        list_layout.addLayout(footer)
        layout.addWidget(list_card, 1)
        return widget

    def _records_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 18, 0, 0)
        layout.setSpacing(14)
        heading = QHBoxLayout()
        heading.addLayout(self._page_heading("发送记录", "选择记录后可查看图片或 PDF、发送检查点，并恢复失败或待确认任务。"), 1)
        self.record_filter = QComboBox()
        self.record_filter.setAccessibleName("发送记录状态筛选")
        self.record_filter.addItem("全部记录", "all")
        self.record_filter.addItem("需要处理", "attention")
        self.record_filter.addItem("进行中", "active")
        self.record_filter.addItem("已完成", "complete")
        self.record_filter.currentIndexChanged.connect(self._refresh_records)
        refresh = QPushButton("刷新记录")
        refresh.setToolTip("刷新发送记录 (Ctrl+R)")
        refresh.clicked.connect(self._refresh_records)
        heading.addWidget(self.record_filter, alignment=Qt.AlignBottom)
        heading.addWidget(refresh, alignment=Qt.AlignBottom)
        layout.addLayout(heading)
        self.records_stack = QStackedWidget()
        self.records_stack.addWidget(
            self._empty_state(
                "暂无文章发送记录",
                "发送测试图只用于检查微信，不计入正式记录；监控或手动发送文章后会显示在这里。",
            )
        )
        self.records = QTableWidget(0, 5)
        self.records.setAccessibleName("发送记录表")
        self.records.setHorizontalHeaderLabels(
            ["发布时间", "来源", "状态", "帖子摘要", "说明"]
        )
        self.records.setAlternatingRowColors(True)
        self.records.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.records.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.records.setSelectionMode(QAbstractItemView.SingleSelection)
        self.records.setWordWrap(False)
        self.records.setTextElideMode(Qt.ElideRight)
        header = self.records.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Interactive)
        self.records.setColumnWidth(1, 200)
        self.records.setColumnWidth(4, 180)
        self.records.verticalHeader().setVisible(False)
        self.records.doubleClicked.connect(self._show_record_content)
        self.records.itemSelectionChanged.connect(self._update_record_actions)
        self.records_stack.addWidget(self.records)
        layout.addWidget(self.records_stack, 1)
        record_actions = QHBoxLayout()
        self.view_record_button = QPushButton("查看发送内容")
        self.view_record_button.setEnabled(False)
        self.view_record_button.clicked.connect(self._show_selected_record)
        self.record_action_hint = QLabel("请先检查微信群中是否已收到：")
        self.record_action_hint.setObjectName("hintText")
        self.record_action_hint.setVisible(False)
        self.resume_record_button = QPushButton("继续发送")
        self.resume_record_button.setEnabled(False)
        self.resume_record_button.setVisible(False)
        self.resume_record_button.clicked.connect(self._resume_selected_record)
        self.mark_sent_button = QPushButton("已经发送，继续处理")
        self.mark_sent_button.setEnabled(False)
        self.mark_sent_button.setVisible(False)
        self.mark_sent_button.clicked.connect(lambda: self._resolve_selected_uncertain(True))
        self.resend_record_button = QPushButton("没有发送，重新发送")
        self.resend_record_button.setEnabled(False)
        self.resend_record_button.setVisible(False)
        self.resend_record_button.clicked.connect(lambda: self._resolve_selected_uncertain(False))
        record_actions.addWidget(self.view_record_button)
        record_actions.addStretch()
        record_actions.addWidget(self.record_action_hint)
        record_actions.addWidget(self.resume_record_button)
        record_actions.addWidget(self.mark_sent_button)
        record_actions.addWidget(self.resend_record_button)
        layout.addLayout(record_actions)
        record_limit = QLabel("最近 100 条 · 使用上方状态筛选定位待处理任务")
        record_limit.setObjectName("hintText")
        layout.addWidget(record_limit)
        return widget

    def _settings_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 18, 0, 0)
        layout.setSpacing(14)
        layout.addLayout(self._page_heading("设置", "调整检测频率，或导出不含敏感内容的诊断信息。"))

        frequency_card, frequency_layout = self._card()
        frequency_title = QLabel("检测频率")
        frequency_title.setObjectName("sectionTitle")
        frequency_layout.addWidget(frequency_title)
        form = QFormLayout()
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(12)
        self.skill_interval = QSpinBox()
        self.skill_interval.setRange(2, 60)
        self.skill_interval.setSuffix(" 分钟")
        self.skill_interval.setMaximumWidth(280)
        self.skill_interval.setValue(int(self.context.storage.get_setting("skill_interval", 2)))
        self.browser_interval = QSpinBox()
        self.browser_interval.setRange(1, 24)
        self.browser_interval.setSuffix(" 小时")
        self.browser_interval.setMaximumWidth(280)
        self.browser_interval.setValue(int(self.context.storage.get_setting("browser_interval", 1)))
        save = QPushButton("保存检测频率")
        save.setObjectName("primaryButton")
        save.clicked.connect(self._save_intervals)
        form.addRow("快速检测", self.skill_interval)
        form.addRow("完整网页检查", self.browser_interval)
        frequency_layout.addLayout(form)
        frequency_hint = QLabel(
            "建议保持 2 分钟 / 1 小时。更频繁会增加网络请求和页面自动化次数；"
            "监控运行中保存后，会同步更新 Windows 任务计划。"
        )
        frequency_hint.setObjectName("hintText")
        frequency_hint.setWordWrap(True)
        frequency_layout.addWidget(frequency_hint)
        frequency_layout.addWidget(save, alignment=Qt.AlignRight)
        layout.addWidget(frequency_card)

        diagnostics_card, diagnostics_layout = self._card()
        diagnostics_header = QHBoxLayout()
        diagnostics_copy = QVBoxLayout()
        diagnostics_copy.setSpacing(3)
        diagnostics_title = QLabel("故障排查")
        diagnostics_title.setObjectName("sectionTitle")
        diagnostics_hint = QLabel("导出日志和环境信息，不包含帖子正文、图片、群名、账号 ID 或登录凭据。")
        diagnostics_hint.setObjectName("hintText")
        diagnostics_hint.setWordWrap(True)
        diagnostics_copy.addWidget(diagnostics_title)
        diagnostics_copy.addWidget(diagnostics_hint)
        diagnostics = QPushButton("导出脱敏诊断包")
        diagnostics.clicked.connect(self._export_diagnostics)
        diagnostics_header.addLayout(diagnostics_copy, 1)
        diagnostics_header.addWidget(diagnostics)
        diagnostics_layout.addLayout(diagnostics_header)
        layout.addWidget(diagnostics_card)

        help_card, help_layout = self._card()
        help_header = QHBoxLayout()
        help_copy = QVBoxLayout()
        help_copy.setSpacing(3)
        help_title = QLabel("帮助与快捷键")
        help_title.setObjectName("sectionTitle")
        help_hint = QLabel("Ctrl+1–5 切换页面 · Ctrl+R 刷新当前状态。所有主要操作均可使用键盘完成。")
        help_hint.setObjectName("hintText")
        help_hint.setWordWrap(True)
        help_copy.addWidget(help_title)
        help_copy.addWidget(help_hint)
        about = QPushButton("关于应用")
        about.clicked.connect(self._show_about)
        help_header.addLayout(help_copy, 1)
        help_header.addWidget(about)
        help_layout.addLayout(help_header)
        layout.addWidget(help_card)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        return scroll

    def refresh_all(self) -> None:
        dashboard_scroll = self.tabs.widget(0)
        scroll_position = (
            dashboard_scroll.verticalScrollBar().value()
            if isinstance(dashboard_scroll, QScrollArea)
            else 0
        )
        planets = self.context.storage.list_monitored_planets()
        list_routes = getattr(self.context.storage, "list_forward_routes", None)
        routes = list_routes() if callable(list_routes) else []
        targets = self.context.storage.list_wechat_targets()
        active_planet_ids = {
            route.planet_id
            for route in routes
            if route.enabled
            and route.validation_status is ValidationStatus.VALID
            and route.duplicate_of_route_id is None
        }
        active_planets = [
            planet for planet in planets if planet.planet_id in active_planet_ids
        ]
        planet_name = f"{len(active_planets)} 个" if active_planets else "尚未配置"
        owner_name = (
            "、".join(item.owner_name for item in active_planets[:3]) or "尚未配置"
        )
        if len(active_planets) > 3:
            owner_name += f" 等 {len(active_planets)} 位"
        self.planet_summary.setText(planet_name)
        self.planet_summary.setToolTip(
            "、".join(item.planet_name for item in active_planets)
        )
        self.owner_summary.setText(owner_name)
        self.owner_summary.setToolTip(
            "、".join(item.owner_name for item in active_planets)
        )
        groups = self.context.storage.list_target_groups()
        self.group_summary.setText(f"{len(targets)} 个 · {len(routes)} 条规则")
        self.group_count_label.setText(
            f"{sum(1 for item in routes if item.enabled)} / 50 已启用"
        )
        selected_planet_id = self.route_planet_combo.currentData()
        route_options = dict(self.available_planets)
        for planet in planets:
            route_options.setdefault(
                planet.planet_id,
                (planet.planet_name, planet.owner_id, planet.owner_name),
            )
        self.route_planet_combo.blockSignals(True)
        self.route_planet_combo.clear()
        for planet_id, (planet_name_option, _owner_id, owner_name_option) in route_options.items():
            self.route_planet_combo.addItem(
                f"{owner_name_option} · {planet_name_option}", planet_id
            )
        if selected_planet_id:
            index = self.route_planet_combo.findData(selected_planet_id)
            if index >= 0:
                self.route_planet_combo.setCurrentIndex(index)
        self.route_planet_combo.blockSignals(False)
        selected_route_id = self._selected_route_id()
        self.route_table.setRowCount(len(routes))
        for row_index, route in enumerate(routes):
            values = (
                route.planet_name,
                route.owner_name,
                route.target_name,
                "群聊" if route.target_type is TargetType.GROUP else "个人",
                "已启用" if route.enabled else "已停用",
                str(route.position + 1),
                {
                    ValidationStatus.VALID: "已验证",
                    ValidationStatus.PENDING: "待重新验证",
                    ValidationStatus.FAILED: "验证失败",
                }[route.validation_status],
                (
                    f"与 {route.duplicate_of_route_id[:8]} 重复"
                    if route.duplicate_of_route_id
                    else "—"
                ),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 0:
                    item.setData(Qt.UserRole, route.route_id)
                if route.duplicate_of_route_id or route.validation_status is ValidationStatus.FAILED:
                    item.setForeground(QColor("#C24141"))
                self.route_table.setItem(row_index, column, item)
            if selected_route_id == route.route_id:
                self.route_table.selectRow(row_index)
        self.route_stack.setCurrentIndex(1 if routes else 0)
        self.group_list.clear()
        for group in groups:
            self.group_list.addItem(group.name)
            self.group_list.item(self.group_list.count() - 1).setToolTip(group.name)
        self.group_stack.setCurrentIndex(1 if groups else 0)
        group_import_idle = self.group_import_thread is None
        self.test_send_button.setEnabled(
            group_import_idle and not self.send_controller.is_busy()
        )
        self.test_send_button.setToolTip("测试图只会发送到文件传输助手")
        validation_idle = self.group_validation_thread is None and group_import_idle
        has_route_source = bool(route_options)
        self.group_name.setEnabled(len(routes) < 50 and validation_idle and has_route_source)
        self.route_planet_combo.setEnabled(validation_idle and has_route_source)
        self.add_group_button.setEnabled(
            len(routes) < 50 and group_import_idle and has_route_source
        )
        self.import_groups_button.setEnabled(
            self.group_validation_thread is None
        )
        self._update_group_actions()
        self._update_route_actions()
        enabled = bool(self.context.storage.get_setting("monitor_enabled", False))
        self.monitor_button.setText("暂停监控" if enabled else "开始监控")
        self.monitor_button.setObjectName("" if enabled else "primaryButton")
        self.monitor_button.style().unpolish(self.monitor_button)
        self.monitor_button.style().polish(self.monitor_button)
        self.hero_title.setText("监控正在运行" if enabled else "监控已暂停")
        self.hero_description.setText(
            "正在按设定频率检查更新；关闭窗口不会中断监控。"
            if enabled
            else "完成下方配置后，即可开始监控星主的新帖子。"
        )
        basic_ready = self._basic_configuration_ready(routes)
        self.monitor_button.setEnabled(enabled or basic_ready)
        self.monitor_button.setToolTip(
            "启动或暂停自动监控"
            if enabled or basic_ready
            else "请按“首次配置”中的步骤完成预览和测试发送"
        )
        self._set_status("运行中" if enabled else "已暂停")
        self._refresh_account_status()
        self._refresh_readiness(routes)
        self._refresh_health()
        self._refresh_records()
        if isinstance(dashboard_scroll, QScrollArea):
            QTimer.singleShot(
                0,
                lambda: dashboard_scroll.verticalScrollBar().setValue(scroll_position),
            )

    def _basic_configuration_ready(self, groups) -> bool:
        planet_ready = bool(self.context.storage.list_monitored_planets())
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        modern_onboarding = int(self.context.storage.get_setting("onboarding_version", 0) or 0) >= 2
        test_ready = bool(self.context.storage.get_setting("test_send_completed_at", ""))
        return bool(
            planet_ready
            and skill_user_id
            and web_user_id == skill_user_id
            and any(route.enabled for route in groups)
            and (test_ready or not modern_onboarding)
        )

    def _refresh_health(self) -> None:
        health = self.context.storage.dashboard_health()
        skill_check = self.context.storage.get_setting("last_skill_check", {}) or {}
        browser_check = self.context.storage.get_setting("last_browser_check", {}) or {}
        check_records = [
            (parsed, record)
            for parsed, record in (
                (self._parse_iso(str(skill_check.get("at", ""))), skill_check),
                (self._parse_iso(str(browser_check.get("at", ""))), browser_check),
            )
            if parsed is not None
        ]
        latest_check = max(check_records, key=lambda item: item[0]) if check_records else None
        if latest_check is None:
            self.health_last_check.setText("尚未运行")
            set_status_tone(self.health_last_check, "neutral")
        else:
            last_check, record = latest_check
            failed = str(record.get("status", "")) == "failed"
            self.health_last_check.setText(
                f"{self._display_datetime(last_check)}{' · 失败' if failed else ' · 正常'}"
            )
            set_status_tone(self.health_last_check, "error" if failed else "success")
        enabled = bool(self.context.storage.get_setting("monitor_enabled", False))
        skill_at = self._parse_iso(str(skill_check.get("at", "")))
        if not enabled:
            next_text = "监控已暂停"
        elif skill_at is None:
            next_text = "任务计划启动后记录"
        else:
            interval = int(self.context.storage.get_setting("skill_interval", 2))
            next_at = skill_at + timedelta(minutes=interval)
            next_text = "即将执行" if next_at <= datetime.now().astimezone() else self._display_datetime(next_at)
        self.health_next_check.setText(next_text)
        self.health_pending.setText(f"{health['pending']} 条")
        attention_count = int(health["needs_attention"])
        self.health_attention.setText(f"{attention_count} 条")
        set_status_tone(self.health_attention, "error" if attention_count else "success")
        recent_sent = self._parse_iso(str(health["recent_sent_at"]))
        self.health_recent_send.setText(self._display_datetime(recent_sent, "暂无"))

    @staticmethod
    def _parse_iso(value: str) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.astimezone()

    @staticmethod
    def _display_datetime(value: datetime | None, fallback: str = "—") -> str:
        return fallback if value is None else value.strftime("%m-%d %H:%M")

    def _refresh_readiness(self, groups) -> None:
        monitored_planets = self.context.storage.list_monitored_planets()
        planet_ready = bool(monitored_planets)
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        account_ready = bool(skill_user_id and web_user_id == skill_user_id)
        group_ready = any(route.enabled for route in groups)
        legacy_completed = (
            int(self.context.storage.get_setting("onboarding_version", 0) or 0) < 2
            and bool(self.context.storage.get_setting("onboarding_completed", False))
        )
        test_ready = legacy_completed or bool(
            self.context.storage.get_setting("test_send_completed_at", "")
        )
        enabled = bool(self.context.storage.get_setting("monitor_enabled", False))
        steps = (
            (account_ready, "登录并确认知识星球账号"),
            (planet_ready, "选择知识星球并确认星主"),
            (group_ready, "添加并验证至少一条转发规则"),
            (test_ready, "向文件传输助手发送测试图"),
            (enabled, "主动开始监控"),
        )
        lines = [
            f"{'已完成' if complete else '待完成'}　{label}"
            for complete, label in steps
        ]
        if all(complete for complete, _label in steps[:4]) and not enabled:
            lines.append(
                f"\n配置摘要：{self.planet_summary.text()} · {self.owner_summary.text()} · "
                f"{sum(1 for route in groups if route.enabled)} 条启用规则。请确认后主动开始监控。"
            )
        self.readiness_label.setText("\n".join(lines))
        completed = sum(1 for complete, _label in steps if complete)
        self.setup_progress.setText(f"{completed} / {len(steps)}")
        set_status_tone(self.setup_progress, "success" if completed == len(steps) else "busy")
        self.setup_action_button.setVisible(not enabled)
        self.setup_action_button.setObjectName("primaryButton")
        if not skill_user_id:
            self.setup_action_button.setText("登录知识星球")
        elif not planet_ready:
            self.setup_action_button.setText("选择知识星球")
        elif not account_ready:
            self.setup_action_button.setText("完成账号验证")
        elif not group_ready:
            self.setup_action_button.setText("添加转发规则")
        elif not test_ready:
            self.setup_action_button.setText("发送测试图")
        else:
            self.setup_action_button.setText("确认配置并开始监控")
        self.setup_action_button.style().unpolish(self.setup_action_button)
        self.setup_action_button.style().polish(self.setup_action_button)

    def _open_next_setup_step(self) -> None:
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        planet_ready = bool(self.context.storage.list_monitored_planets())
        if not skill_user_id:
            self.tabs.setCurrentIndex(1)
            self.account_button.setFocus(Qt.OtherFocusReason)
        elif not planet_ready:
            self.tabs.setCurrentIndex(1)
            self.planet_combo.setFocus(Qt.OtherFocusReason)
        elif web_user_id != skill_user_id:
            self.tabs.setCurrentIndex(1)
            self._start_unified_login()
        elif not any(
            route.enabled for route in self.context.storage.list_forward_routes()
        ):
            self.tabs.setCurrentIndex(2)
            self.group_name.setFocus(Qt.OtherFocusReason)
        elif (
            int(self.context.storage.get_setting("onboarding_version", 0) or 0) >= 2
            and not self.context.storage.get_setting("test_send_completed_at", "")
        ):
            self.tabs.setCurrentIndex(2)
            self.test_send_button.setFocus(Qt.OtherFocusReason)
        else:
            self._toggle_monitor()

    def _update_group_actions(self, *_args) -> None:
        self._update_route_actions()

    def _move_group(self, offset: int) -> None:
        row = self.group_list.currentRow()
        destination = row + offset
        if row < 0 or destination < 0 or destination >= self.group_list.count():
            return
        item = self.group_list.takeItem(row)
        self.group_list.insertItem(destination, item)
        self.group_list.setCurrentRow(destination)
        self._save_group_order()

    def _refresh_account_status(self) -> None:
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        skill_user_name = str(self.context.storage.get_setting("skill_user_name", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        web_identity_check = str(
            self.context.storage.get_setting("web_identity_check", "")
        )
        self.account_hint.setVisible(not (skill_user_id and web_user_id == skill_user_id))
        self.switch_account_button.setVisible(bool(skill_user_id))
        self.account_button.setVisible(not bool(skill_user_id))
        self.account_button.setText("登录知识星球")
        if skill_user_id and web_user_id == skill_user_id:
            if web_identity_check == "official_cli":
                self._set_account_status(
                    f"已授权：{skill_user_name} · 所选星球访问正常"
                )
            elif web_identity_check == "group_access":
                self._set_account_status("网页登录有效 · 所选星球访问正常")
            else:
                self._set_account_status(f"已登录：{skill_user_name} · 授权与网页会话均有效")
        elif skill_user_id:
            self._set_account_status(f"已授权：{skill_user_name} · 等待网页账号确认")
        else:
            self._set_account_status("尚未登录")

    def _set_account_status(self, text: str) -> None:
        self.account_status.setText(text)
        self.account_status.setAccessibleName(f"知识星球账号状态：{text}")
        set_status_tone(self.account_status, status_tone(text))

    def _set_status(self, text: str) -> None:
        self.status.setText(f"●  {text}")
        self.status.setAccessibleName(f"应用状态：{text}")
        set_status_tone(self.status, status_tone(text))

    def _activate_main_window(self) -> None:
        """Return focus after a user-initiated WeChat validation flow."""
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            handle = int(self.winId())
            ctypes.windll.user32.ShowWindow(handle, 9)  # SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(handle)

    def _tab_changed(self, index: int) -> None:
        if index not in (1, 2):
            return
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        if skill_user_id and not self.planet_combo.count():
            QTimer.singleShot(0, self._load_planets)
        if index == 2:
            return
        planet_id = str(self.context.storage.get_setting("planet_id", ""))
        if (
            not self.article_table.rowCount()
            and self.owner_posts_thread is None
            and skill_user_id
            and planet_id
        ):
            self._load_owner_posts()

    def _load_owner_posts(self, *, force_full: bool = False) -> None:
        if self.owner_posts_thread is not None:
            return
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        if not skill_user_id:
            self.article_status.setText("请先完成知识星球授权")
            return
        if not self.context.storage.get_setting("planet_id"):
            self.article_status.setText("请先选择并保存知识星球")
            return
        account_id = skill_user_id
        planet_id = str(self.context.storage.get_setting("planet_id", ""))
        cache = load_owner_posts_cache(self.context, account_id, planet_id)
        if cache is not None and cache.posts and not force_full:
            self._display_owner_posts(
                list(cache.posts),
                "显示上次缓存 · 正在检查更新…",
            )
        elif force_full:
            self.article_status.setText("正在完整刷新最近文章…")
        else:
            self.article_status.setText("正在首次加载最近文章…")
        self.save_planet_button.setEnabled(False)
        self.save_planet_button.setText(
            "正在完整刷新…" if force_full else "正在检查更新…"
        )
        self.preview_selected_article_button.setEnabled(False)
        self.owner_posts_thread = OwnerPostsThread(
            self.context,
            force_full=force_full,
        )
        self.owner_posts_thread.succeeded.connect(self._owner_posts_succeeded)
        self.owner_posts_thread.failed.connect(self._owner_posts_failed)
        self.owner_posts_thread.finished.connect(self._owner_posts_finished)
        self.owner_posts_thread.start()

    def _owner_posts_succeeded(self, result: OwnerPostsResult) -> None:
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        skill_user_name = str(self.context.storage.get_setting("skill_user_name", ""))
        if skill_user_id:
            self.context.storage.set_setting("web_user_id", skill_user_id)
            self.context.storage.set_setting("web_user_name", skill_user_name)
            self.context.storage.set_setting("web_identity_check", "official_cli")
            self._set_account_status(
                f"已授权：{skill_user_name} · 所选星球访问正常"
            )
        posts = list(result.posts)
        if result.status == "updated":
            status = f"已更新 {result.new_count} 篇 · 共显示最近 {len(posts)} 篇"
        elif result.status == "full":
            status = (
                f"完整刷新完成 · 共显示最近 {len(posts)} 篇"
                if result.had_cache
                else f"已加载最近 {len(posts)} 篇"
            )
        elif posts:
            status = f"没有新文章 · 共显示最近 {len(posts)} 篇"
        else:
            status = "主题流前 30 条中没有找到该星主的原贴"
        self._display_owner_posts(posts, status)

    def _display_owner_posts(
        self,
        posts: list[ExtractedPost],
        status: str,
    ) -> None:
        self.owner_posts = {post.payload.topic_id: post for post in posts}
        self.article_table.setRowCount(0)
        candidates = {
            str(item["topic_id"]): item
            for item in self.context.storage.list_topic_candidates()
        }
        for post in posts:
            row = self.article_table.rowCount()
            self.article_table.insertRow(row)
            published = QTableWidgetItem(self._display_published_at(post.payload.published_at))
            published.setData(Qt.UserRole, post.payload.topic_id)
            parsed = DetectionPipeline._parse_published_at(post.payload.published_at)
            expected = "—" if parsed is None else self._display_datetime(parsed + timedelta(minutes=10))
            route_count = len(
                self.context.storage.enabled_routes_for_planet(post.payload.planet_id)
            )
            candidate = candidates.get(post.payload.topic_id)
            candidate_status = {
                "waiting": "等待发布满 10 分钟",
                "retry": "评论抓取重试中",
                "queued": "已进入发送队列",
                "needs_attention": "需要处理",
                "cancelled": "已取消",
            }.get(str(candidate.get("status")) if candidate else "", "")
            title = QTableWidgetItem(self._article_title(post))
            title.setText(
                f"{self._article_title(post)} · {candidate_status}"
                if candidate_status
                else self._article_title(post)
            )
            title.setToolTip(post.payload.text.strip() or "（无文字正文）")
            planet_item = QTableWidgetItem(post.payload.planet_name)
            planet_item.setData(Qt.UserRole, post.payload.topic_id)
            self.article_table.setItem(row, 0, planet_item)
            self.article_table.setItem(row, 1, QTableWidgetItem(post.payload.owner_name))
            self.article_table.setItem(row, 2, published)
            self.article_table.setItem(row, 3, QTableWidgetItem(expected))
            self.article_table.setItem(row, 4, QTableWidgetItem(str(route_count)))
            self.article_table.setItem(row, 5, title)
        if posts:
            self.article_table.selectRow(0)
        self.article_status.setText(status)
        self.article_status.setToolTip("")

    def _owner_posts_failed(self, detail: str) -> None:
        if self.owner_posts:
            self.article_status.setText("显示上次缓存 · 更新检查失败，可稍后重试")
            self.article_status.setToolTip(detail)
        else:
            self.article_status.setText(f"文章加载失败：{detail}")

    def _owner_posts_finished(self) -> None:
        can_refresh = bool(
            self.planet_combo.currentData()
            or self.context.storage.get_setting("planet_id", "")
        )
        self.save_planet_button.setEnabled(can_refresh)
        self._update_planet_save_button()
        if self.owner_posts_thread:
            self.owner_posts_thread.deleteLater()
        self.owner_posts_thread = None
        self._update_article_actions()

    def _update_article_actions(self) -> None:
        has_selection = bool(self.article_table.selectedItems())
        idle = self.owner_posts_thread is None and self.manual_latest_thread is None
        self.preview_selected_article_button.setEnabled(has_selection and idle)

    @staticmethod
    def _article_title(post: ExtractedPost) -> str:
        first_line = next(
            (line.strip() for line in post.payload.text.splitlines() if line.strip()),
            "",
        )
        if not first_line:
            if post.pdf_files:
                first_name = post.pdf_files[0].name
                return first_name if len(first_name) <= 48 else first_name[:48] + "…"
            return "图片帖子" if post.image_urls else "无文字正文"
        return first_line if len(first_line) <= 48 else first_line[:48] + "…"

    @staticmethod
    def _record_summary(payload: PostPayload) -> str:
        first_line = next(
            (
                " ".join(line.split())
                for line in payload.text.splitlines()
                if line.strip()
            ),
            "",
        )
        if first_line:
            return first_line
        for source_file in payload.source_files:
            name = str(source_file.get("name", "")).strip()
            if name:
                return name
        if payload.source_files:
            return "文件帖子"
        if payload.source_images:
            return "图片帖子"
        return "无文字正文"

    @staticmethod
    def _record_source(payload: PostPayload) -> str:
        planet_name = payload.planet_name.strip() or "未知星球"
        owner_name = payload.owner_name.strip() or "未知星主"
        return f"{planet_name} · {owner_name}"

    @staticmethod
    def _display_published_at(value: str) -> str:
        parsed = DetectionPipeline._parse_published_at(value)
        if parsed is None:
            return value
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M")

    def _toggle_monitor(self) -> None:
        enabled = bool(self.context.storage.get_setting("monitor_enabled", False))
        if enabled:
            self.context.storage.set_setting("monitor_enabled", False)
            self.refresh_all()
            return
        required = ("planet_id", "planet_name", "owner_id", "owner_name")
        if not all(self.context.storage.get_setting(key) for key in required):
            QMessageBox.warning(self, "配置不完整", "请先选择知识星球并确认星主。")
            return
        if not any(
            route.enabled for route in self.context.storage.list_forward_routes()
        ):
            QMessageBox.warning(self, "配置不完整", "请至少添加一条已启用的转发规则。")
            return
        if int(self.context.storage.get_setting("onboarding_version", 0) or 0) >= 2:
            if not self.context.storage.get_setting("test_send_completed_at", ""):
                QMessageBox.warning(self, "尚未测试微信", "请先向文件传输助手发送测试图。")
                self.tabs.setCurrentIndex(2)
                return
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        if not skill_user_id:
            QMessageBox.warning(self, "尚未登录知识星球", "请先点击“登录知识星球”完成账号登录和授权。")
            return
        if not web_user_id:
            self.monitor_start_pending = True
            self.monitor_button.setEnabled(False)
            self._set_status("正在验证知识星球访问权限")
            self.tabs.setCurrentIndex(1)
            self._start_unified_login()
            return
        if skill_user_id != web_user_id:
            QMessageBox.critical(self, "知识星球账号不一致", "知识星球授权与网页登录不是同一个账号，不能启动监控。")
            return
        self._enable_monitor()

    def _preview_selected_article(self) -> None:
        selected = self.article_table.selectedItems()
        if not selected:
            return
        topic_id = str(self.article_table.item(selected[0].row(), 0).data(Qt.UserRole) or "")
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        if not topic_id or not skill_user_id or web_user_id != skill_user_id:
            QMessageBox.warning(self, "账号尚未就绪", "请先完成知识星球登录与账号确认。")
            return
        selected_post = self.owner_posts.get(topic_id)
        if selected_post is None:
            QMessageBox.warning(self, "文章缓存已变化", "请先刷新文章列表后再生成预览。")
            return
        self._start_manual_latest(
            topic_id,
            preview_only=True,
            selected_post=selected_post,
        )

    def _request_manual_send(self, topic_id: str | None) -> None:
        if self.send_controller.is_busy():
            QMessageBox.warning(self, "当前正在发送", "请等待当前发送任务结束后再操作。")
            return
        required = ("planet_id", "planet_name", "owner_id", "owner_name")
        if not all(self.context.storage.get_setting(key) for key in required):
            QMessageBox.warning(self, "配置不完整", "请先选择知识星球并确认星主。")
            return
        planet_id = str(self.context.storage.get_setting("planet_id", ""))
        if not self.context.storage.enabled_routes_for_planet(planet_id):
            QMessageBox.warning(self, "配置不完整", "当前星球至少需要一条已启用的转发规则。")
            return
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        if not skill_user_id:
            QMessageBox.warning(self, "尚未登录知识星球", "请先点击“登录知识星球”完成账号登录和授权。")
            return
        if not web_user_id:
            self.manual_send_pending = True
            self.manual_pending_topic_id = topic_id
            self._set_status("正在验证知识星球访问权限")
            self.tabs.setCurrentIndex(1)
            self._start_unified_login()
            return
        if skill_user_id != web_user_id:
            QMessageBox.critical(self, "知识星球账号不一致", "知识星球授权与网页登录不是同一个账号，不能读取文章。")
            return
        self._start_manual_latest(topic_id)

    def _start_manual_latest(
        self,
        topic_id: str | None = None,
        *,
        preview_only: bool = False,
        selected_post: ExtractedPost | None = None,
    ) -> None:
        if self.manual_latest_thread is not None:
            return
        self.manual_preview_only = preview_only
        self.preview_selected_article_button.setEnabled(False)
        if preview_only:
            self.preview_selected_article_button.setText("正在生成预览…")
        self._set_status("正在读取并准备文章内容")
        self.manual_latest_thread = ManualLatestThread(
            self.context,
            topic_id,
            selected_post=selected_post,
        )
        self.manual_latest_thread.succeeded.connect(self._manual_latest_succeeded)
        self.manual_latest_thread.failed.connect(self._manual_latest_failed)
        self.manual_latest_thread.finished.connect(self._manual_latest_finished)
        self.manual_latest_thread.start()

    def _manual_latest_succeeded(self, preparation: ManualPostPreparation) -> None:
        if self.manual_preview_only:
            try:
                send_requested = self._show_generated_preview(preparation)
                self.context.storage.set_setting(
                    "preview_completed_topic_id",
                    preparation.payload.topic_id,
                )
                self.context.storage.set_setting(
                    "preview_completed_at",
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                )
                self._set_status("本地预览已生成")
            except Exception:
                self._discard_manual_preparation(preparation)
                raise
            if send_requested:
                self._confirm_and_enqueue_manual_send(preparation)
            else:
                self._discard_manual_preparation(preparation)
            self.refresh_all()
            return
        self._confirm_and_enqueue_manual_send(preparation)

    def _confirm_and_enqueue_manual_send(
        self,
        preparation: ManualPostPreparation,
    ) -> None:
        routes = self.context.storage.enabled_routes_for_planet(
            preparation.payload.planet_id
        )
        target_names = [route.target_name for route in routes]
        if not target_names:
            self._discard_manual_preparation(preparation)
            QMessageBox.warning(self, "转发规则已变化", "当前星球没有可用目标，请重新配置后再操作。")
            return
        names = "\n".join(f"• {name}" for name in target_names)
        excerpt = preparation.payload.text.strip().replace("\n", " ")
        if len(excerpt) > 140:
            excerpt = excerpt[:140] + "…"
        sent_before = self.context.storage.was_topic_sent(preparation.payload.topic_id)
        repeat_warning = "\n\n注意：这篇帖子以前已经发送成功过，本次将再次发送。" if sent_before else ""
        content_summary = f"将发送 {len(preparation.pages)} 张正文评论长图"
        if preparation.files:
            content_summary += f"，随后发送 {len(preparation.files)} 个 PDF 文件。"
        else:
            content_summary += "。"
        answer = QMessageBox.warning(
            self,
            "确认发送文章",
            f"星主：{preparation.payload.owner_name}\n"
            f"发布时间：{preparation.payload.published_at}\n"
            f"内容：{excerpt or '（无文字正文）'}\n\n"
            f"{content_summary}\n\n"
            f"将真实发送到以下 {len(target_names)} 个微信群或个人：\n{names}"
            f"{repeat_warning}\n\n"
            "发送期间请按界面提示暂时不要操作鼠标和键盘。确认发送吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            self._discard_manual_preparation(preparation)
            self._set_status("已取消发送文章")
            return
        post_id: int | None = None
        try:
            post_id = self.context.storage.enqueue_manual_post(
                preparation.payload,
                preparation.queue_topic_id,
                [
                    (str(page.encrypted_path), page.width, page.height)
                    for page in preparation.pages
                ],
                encrypted_files=[
                    (str(file.encrypted_path), file.name, file.size)
                    for file in preparation.files
                ],
            )
            self.send_controller.request_manual_send(post_id, target_names)
        except Exception as error:
            if post_id is not None:
                self.context.storage.cancel_post(post_id, "手动发送未能启动")
            QMessageBox.critical(self, "无法开始发送", str(error))
            return
        self._refresh_records()

    def _manual_latest_failed(self, detail: str) -> None:
        self._set_status("生成预览失败" if self.manual_preview_only else "读取文章失败")
        QMessageBox.critical(
            self,
            "无法生成预览" if self.manual_preview_only else "无法读取文章",
            detail,
        )

    def _manual_latest_finished(self) -> None:
        self.preview_selected_article_button.setText("预览内容（可发送）")
        if self.manual_latest_thread:
            self.manual_latest_thread.deleteLater()
        self.manual_latest_thread = None
        self.manual_preview_only = False
        self.refresh_all()
        self._update_article_actions()

    def _show_generated_preview(self, preparation: ManualPostPreparation) -> bool:
        dialog = QDialog(self)
        is_pdf = bool(preparation.files)
        dialog.setWindowTitle("正文评论长图与 PDF 预览" if is_pdf else "本地长图预览")
        dialog.resize(780, 700)
        layout = QVBoxLayout(dialog)
        route_loader = getattr(self.context.storage, "enabled_routes_for_planet", None)
        legacy_preview = not callable(route_loader)
        target_names = (
            [route.target_name for route in route_loader(preparation.payload.planet_id)]
            if callable(route_loader)
            else [target.name for target in self.context.storage.list_target_groups()]
        )
        send_available = bool(target_names) and not self.send_controller.is_busy()
        next_step = (
            f"确认无误后，可直接发送到 {len(target_names)} 个目标。"
            if target_names
            else "尚未配置可用规则；完成预览后，请先添加并验证目标。"
        )
        asset_summary = f"共 {len(preparation.pages)} 张正文评论长图"
        if is_pdf:
            asset_summary += (
                f"，以及 {len(preparation.files)} 个 PDF；发送时长图在前、PDF 在后。\n"
                if not legacy_preview
                else f"；PDF 模式：只发送下列 PDF，共 {len(preparation.files)} 个。\n"
            )
        else:
            asset_summary += "。\n"
        summary = QLabel(
            f"{preparation.payload.owner_name} · "
            f"{self._display_published_at(preparation.payload.published_at)} · "
            f"{asset_summary}{next_step}"
        )
        summary.setObjectName("hintText")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(16)
        for page in preparation.pages:
            pixmap = QPixmap()
            if not pixmap.loadFromData(self.context.vault.read(page.encrypted_path)):
                raise RuntimeError(f"第 {page.page_index + 1} 张预览无法读取")
            image = QLabel()
            image.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            image.setAccessibleName(f"正文评论长图第 {page.page_index + 1} 张")
            image.setPixmap(pixmap.scaledToWidth(640, Qt.SmoothTransformation))
            preview_layout.addWidget(image)
        for index, file in enumerate(preparation.files, start=1):
            item = QFrame()
            item.setObjectName("sectionCard")
            item_layout = QVBoxLayout(item)
            item_layout.setContentsMargins(16, 14, 16, 14)
            name = QLabel(f"PDF {index}. {file.name}")
            name.setObjectName("sectionTitle")
            name.setWordWrap(True)
            size = QLabel(f"PDF 文件 · {self._format_byte_size(file.size)}")
            size.setObjectName("hintText")
            item_layout.addWidget(name)
            item_layout.addWidget(size)
            preview_layout.addWidget(item)
        preview_layout.addStretch()
        scroll.setWidget(preview)
        layout.addWidget(scroll, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        close = QPushButton("完成预览")
        close.clicked.connect(dialog.reject)
        send = QPushButton(
            ("发送 PDF 到群" if is_pdf else "发送图片到群")
            if legacy_preview
            else "发送到目标"
        )
        send.setObjectName("primaryButton")
        send.setAccessibleName(
            "发送正文评论长图和 PDF 到目标" if is_pdf else "发送正文评论长图到目标"
        )
        send.setEnabled(send_available)
        send.setToolTip(
            f"发送到 {len(target_names)} 个目标"
            if target_names
            else "请先添加并验证至少一条转发规则"
        )
        send.setDefault(send_available)
        send.clicked.connect(dialog.accept)
        actions.addWidget(close)
        actions.addWidget(send)
        layout.addLayout(actions)
        return dialog.exec() == QDialog.Accepted

    @staticmethod
    def _format_byte_size(value: int) -> str:
        size = max(0, int(value))
        if size < 1024:
            return f"{size} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / (1024 * 1024):.1f} MB"

    def _discard_manual_preparation(self, preparation: ManualPostPreparation) -> None:
        records_root = self.context.paths.records.resolve()
        for asset in (*preparation.pages, *preparation.files):
            candidate = asset.encrypted_path.resolve()
            if records_root in candidate.parents:
                candidate.unlink(missing_ok=True)
                parent = candidate.parent
                if parent != records_root and parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()

    @staticmethod
    def _unique_topic_ids(values) -> list[str]:
        return list(dict.fromkeys(str(value) for value in values if str(value)))

    def _owner_topic_ids_for_monitor(
        self,
        *,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
    ) -> list[str]:
        try:
            return MainWindow._unique_topic_ids(
                self.context.zsxq.owner_topic_ids(group_id, owner_id)
            )
        except Exception as error:
            if not is_skill_permission_error(error):
                raise
            # A planet may allow web access while its optional CLI Skill is disabled.
            # Reuse the authenticated browser session only for that explicit case.
            return KnowledgePlanetBrowser(self.context.paths).fetch_owner_topic_ids(
                group_id=group_id,
                group_name=group_name,
                owner_id=owner_id,
                owner_name=owner_name,
                limit=30,
            )

    def _enable_monitor(self) -> None:
        list_routes = getattr(self.context.storage, "list_forward_routes", None)
        routes = list_routes() if callable(list_routes) else []
        duplicates = [route for route in routes if route.duplicate_of_route_id]
        if duplicates:
            QMessageBox.warning(
                self,
                "存在重复规则",
                "请先在“转发规则”页处理标红的重复规则，再开始监控。",
            )
            return
        enabled_routes = [route for route in routes if route.enabled]
        if enabled_routes:
            planets = {
                planet.planet_id: planet
                for planet in self.context.storage.list_monitored_planets()
            }
            for planet_id in dict.fromkeys(route.planet_id for route in enabled_routes):
                planet = planets[planet_id]
                if planet.baseline_topic_ids:
                    continue
                try:
                    observed = MainWindow._owner_topic_ids_for_monitor(
                        self,
                        group_id=planet.planet_id,
                        group_name=planet.planet_name,
                        owner_id=planet.owner_id,
                        owner_name=planet.owner_name,
                    )
                except Exception as error:
                    QMessageBox.critical(
                        self,
                        "无法建立监控基线",
                        f"暂时无法读取“{planet.planet_name}”的星主最新主题，监控尚未启动。\n\n{error}",
                    )
                    return
                self.context.storage.set_planet_baseline(
                    planet.planet_id, observed, enabled=True
                )
            self.context.storage.set_setting("monitor_enabled", True)
            self.context.storage.set_setting("onboarding_completed", True)
            try:
                WindowsTaskScheduler().install(
                    int(self.context.storage.get_setting("skill_interval", 2)),
                    int(self.context.storage.get_setting("browser_interval", 1)),
                )
            except Exception as error:
                self.context.storage.set_setting("monitor_enabled", False)
                QMessageBox.critical(self, "任务计划创建失败", str(error))
            self.refresh_all()
            return
        if self.context.storage.get_setting("owner_topic_baseline", None) is None:
            group_id = str(self.context.storage.get_setting("planet_id", ""))
            owner_id = str(self.context.storage.get_setting("owner_id", ""))
            try:
                observed = MainWindow._owner_topic_ids_for_monitor(
                    self,
                    group_id=group_id,
                    group_name=str(self.context.storage.get_setting("planet_name", "")),
                    owner_id=owner_id,
                    owner_name=str(self.context.storage.get_setting("owner_name", "")),
                )
            except Exception as error:
                QMessageBox.critical(
                    self,
                    "无法建立监控基线",
                    f"暂时无法读取星主最新主题，监控尚未启动。\n\n{error}",
                )
                return
            known = [
                str(value)
                for value in self.context.storage.get_setting("known_topic_ids", [])
            ]
            self.context.storage.set_setting("owner_topic_baseline", observed)
            self.context.storage.set_setting("owner_topic_observed", observed)
            self.context.storage.set_setting(
                "owner_topic_observed_scope",
                {
                    "account_id": str(
                        self.context.storage.get_setting("skill_user_id", "")
                    ),
                    "group_id": group_id,
                    "owner_id": owner_id,
                    "topic_ids": observed,
                    "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                },
            )
            self.context.storage.set_setting(
                "known_topic_ids",
                (
                    known
                    + [topic_id for topic_id in observed if topic_id not in known]
                )[-500:],
            )
            self.context.storage.set_setting("known_topic_baseline_initialized", True)
        self.context.storage.set_setting("monitor_enabled", True)
        self.context.storage.set_setting("onboarding_completed", True)
        try:
            WindowsTaskScheduler().install(
                int(self.context.storage.get_setting("skill_interval", 2)),
                int(self.context.storage.get_setting("browser_interval", 1)),
            )
        except Exception as error:
            self.context.storage.set_setting("monitor_enabled", False)
            QMessageBox.critical(self, "任务计划创建失败", str(error))
        self.refresh_all()

    def _load_planets(self) -> None:
        if self.planet_list_thread is not None:
            return
        self.planet_list_load_failed = False
        self.planet_combo.setEnabled(False)
        self.save_planet_button.setEnabled(False)
        self.save_planet_button.setText("正在加载星球…")
        self.owner_detail.setText("正在读取可选择的知识星球；可继续使用其他页面。")
        self.owner_detail.setVisible(True)
        self.planet_list_thread = PlanetListThread(self.context.zsxq)
        self.planet_list_thread.succeeded.connect(self._planet_list_succeeded)
        self.planet_list_thread.failed.connect(self._planet_list_failed)
        self.planet_list_thread.finished.connect(self._planet_list_finished)
        self.planet_list_timeout.start()
        self.planet_list_thread.start()

    def _planet_list_succeeded(self, groups: list) -> None:
        self.planet_list_load_failed = False
        self.planet_combo.clear()
        self.available_planets = {
            str(group.group_id): (
                str(group.name),
                str(group.owner_id),
                str(group.owner_name),
            )
            for group in groups
        }
        saved_group_id = str(self.context.storage.get_setting("planet_id", ""))
        saved_index = -1
        for group in groups:
            self.planet_combo.addItem(
                f"{group.name} · 星主 {group.owner_name}",
                userData=group,
            )
            if str(group.group_id) == saved_group_id:
                saved_index = self.planet_combo.count() - 1
            self.planet_combo.setItemData(
                self.planet_combo.count() - 1,
                f"{group.name} · 星主 {group.owner_name}",
                Qt.ToolTipRole,
            )
        if saved_index >= 0:
            self.planet_combo.setCurrentIndex(saved_index)
        self.planet_combo.currentIndexChanged.connect(self._planet_changed, Qt.UniqueConnection)
        self._planet_changed(self.planet_combo.currentIndex())
        if not groups:
            self.owner_detail.setText("当前账号下没有可选择的知识星球")
            self.owner_detail.setVisible(True)
            self.planet_list_load_failed = True
            self.save_planet_button.setEnabled(True)
            self.save_planet_button.setText("重新加载星球")
        self.refresh_all()

    def _planet_list_failed(self, detail: str) -> None:
        self.planet_list_load_failed = True
        self.owner_detail.setText(f"星球列表自动加载失败：{detail}")
        self.owner_detail.setVisible(True)
        self.save_planet_button.setEnabled(True)
        self.save_planet_button.setText("重新加载星球")

    def _planet_list_finished(self) -> None:
        self.planet_list_timeout.stop()
        self.planet_combo.setEnabled(True)
        if self.planet_list_thread:
            self.planet_list_thread.deleteLater()
        self.planet_list_thread = None

    def _planet_list_timed_out(self) -> None:
        if self.planet_list_thread is None:
            return
        self.planet_list_thread.requestInterruption()
        self.planet_list_load_failed = True
        self.planet_combo.setEnabled(True)
        self.save_planet_button.setEnabled(True)
        self.save_planet_button.setText("重新加载星球")
        self.owner_detail.setText("读取超过 45 秒，已停止等待；账号和已保存配置没有改变。")
        self.owner_detail.setVisible(True)

    def _planet_changed(self, index: int) -> None:
        group = self.planet_combo.itemData(index)
        if group is not None:
            self.planet_list_load_failed = False
        has_saved_planet = bool(self.context.storage.get_setting("planet_id", ""))
        self.save_planet_button.setEnabled(group is not None or has_saved_planet)
        self._update_planet_save_button()
        if group:
            self.owner_detail.setText(f"星主：{group.owner_name}（账号 ID：{group.owner_id}）")
            self.owner_detail.setVisible(False)
        else:
            self.owner_detail.setText("选择星球后自动显示星主")
            self.owner_detail.setVisible(True)

    def _update_planet_save_button(self) -> None:
        group = self.planet_combo.currentData()
        saved_group_id = str(self.context.storage.get_setting("planet_id", ""))
        if group is not None and str(group.group_id) != saved_group_id:
            self.save_planet_button.setText("保存并加载文章")
        elif saved_group_id:
            self.save_planet_button.setText("完整刷新文章")
        else:
            self.save_planet_button.setText("保存并加载文章")

    def _save_planet(self) -> None:
        group = self.planet_combo.currentData()
        if not group:
            if self.planet_list_load_failed:
                self._load_planets()
            elif self.context.storage.get_setting("planet_id", ""):
                self._load_owner_posts(force_full=True)
            return
        current_group_id = str(self.context.storage.get_setting("planet_id", ""))
        if str(group.group_id) == current_group_id:
            save_monitored = getattr(self.context.storage, "upsert_monitored_planet", None)
            if callable(save_monitored):
                save_monitored(
                    str(group.group_id),
                    str(group.name),
                    str(group.owner_id),
                    str(group.owner_name),
                )
            skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
            if skill_user_id:
                self._load_owner_posts(force_full=True)
            else:
                self._start_unified_login()
            return
        self.context.storage.set_setting("planet_id", group.group_id)
        self.context.storage.set_setting("planet_name", group.name)
        self.context.storage.set_setting("owner_id", group.owner_id)
        self.context.storage.set_setting("owner_name", group.owner_name)
        save_monitored = getattr(self.context.storage, "upsert_monitored_planet", None)
        if callable(save_monitored):
            save_monitored(
                str(group.group_id),
                str(group.name),
                str(group.owner_id),
                str(group.owner_name),
            )
        self.context.storage.set_setting("preview_completed_topic_id", "")
        self.context.storage.set_setting("preview_completed_at", "")
        self.context.storage.set_setting("onboarding_version", 2)
        self.owner_posts.clear()
        self.article_table.setRowCount(0)
        self.article_status.setText("正在通过知识星球授权加载文章…")
        self.refresh_all()
        self._load_owner_posts(force_full=True)

    def _start_account_switch(self) -> None:
        if self.unified_login_thread is not None or self.browser_login_thread is not None:
            return
        answer = QMessageBox.warning(
            self,
            "切换知识星球账号",
            "切换后会停止监控、退出当前知识星球授权，并清除当前星球选择。\n"
            "目标微信群不会改变。\n\n"
            "接下来请在专用浏览器中登录新账号并同意授权。继续吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.account_switch_previous_user_id = str(
            self.context.storage.get_setting("skill_user_id", "")
        )
        self.account_switch_previous_user_name = str(
            self.context.storage.get_setting("skill_user_name", "")
        )
        self.account_switch_pending = True
        self._start_unified_login(switch_account=True)

    def _clear_account_selection(self) -> None:
        self.context.storage.invalidate_all_routes()
        defaults = {
            "monitor_enabled": False,
            "skill_user_id": "",
            "skill_user_name": "",
            "web_user_id": "",
            "web_user_name": "",
            "web_identity_check": "",
            "planet_id": "",
            "planet_name": "",
            "owner_id": "",
            "owner_name": "",
            "known_topic_ids": [],
            "known_topic_baseline_initialized": False,
            "owner_topic_baseline": None,
            "owner_topic_observed": None,
            "owner_topic_observed_scope": None,
            "hashtag_baseline": None,
            "preview_completed_topic_id": "",
            "preview_completed_at": "",
            "test_send_completed_at": "",
            "onboarding_completed": False,
        }
        for key, value in defaults.items():
            self.context.storage.set_setting(key, value)
        self.owner_posts.clear()
        self.article_table.setRowCount(0)
        self.planet_combo.clear()
        self.planet_list_load_failed = False
        self.planet_combo.setEnabled(True)
        self.save_planet_button.setEnabled(False)
        self.save_planet_button.setText("保存并加载文章")
        self.owner_detail.setText("切换账号后，请重新选择知识星球")
        self.article_status.setText("完成新账号登录后再加载文章")

    def _start_unified_login(self, *, switch_account: bool = False) -> None:
        if self.unified_login_thread is not None or self.browser_login_thread is not None:
            return
        group_id = "" if switch_account else str(
            self.context.storage.get_setting("planet_id", "")
        )
        force_web_relogin = self._should_force_web_relogin(
            switch_account=switch_account,
        )
        self.account_button.setEnabled(False)
        self.switch_account_button.setEnabled(False)
        self.account_button.setText(
            "正在切换…"
            if switch_account
            else "正在检查…"
        )
        self._set_account_status(
            "正在切换知识星球账号…"
            if switch_account
            else "正在检查知识星球账号与网页会话…"
        )
        self.unified_login_thread = UnifiedLoginThread(
            KnowledgePlanetBrowser(self.context.paths),
            self.context.zsxq,
            group_id,
            force_web_relogin=force_web_relogin,
            switch_account=switch_account,
            previous_user_id=(
                self.account_switch_previous_user_id if switch_account else ""
            ),
        )
        self.unified_login_thread.progress.connect(self._set_account_status)
        self.unified_login_thread.succeeded.connect(self._unified_login_succeeded)
        self.unified_login_thread.failed.connect(self._unified_login_failed)
        self.unified_login_thread.finished.connect(self._unified_login_finished)
        self.unified_login_thread.start()

    @staticmethod
    def _should_force_web_relogin(
        *,
        switch_account: bool,
    ) -> bool:
        return switch_account

    def _unified_login_succeeded(self, result: UnifiedLoginResult) -> None:
        switched = self.account_switch_pending
        self.account_switch_pending = False
        skill_identity = result.skill_identity
        if switched:
            self._clear_account_selection()
        self.context.storage.set_setting("skill_user_id", skill_identity.user_id)
        self.context.storage.set_setting("skill_user_name", skill_identity.name)
        if result.web_identity is None:
            self._set_account_status(
                f"授权已完成：{skill_identity.name} · 网页账号尚待选择星球后确认"
            )
            self._load_planets()
            if switched:
                self.account_hint.setText(
                    "新账号授权已返回；请选择一个星球，应用会再确认同一账号的网页访问权限。"
                )
            return
        self._accept_web_identity(result.web_identity)

    def _accept_web_identity(self, identity) -> None:
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        if not identity.user_id:
            skill_user_name = str(self.context.storage.get_setting("skill_user_name", ""))
            self.context.storage.set_setting("web_user_id", skill_user_id)
            self.context.storage.set_setting("web_user_name", skill_user_name)
            self.context.storage.set_setting("web_identity_check", "group_access")
            self._set_account_status("网页登录有效 · 所选星球访问正常")
            return
        if not skill_user_id:
            self._set_account_status("知识星球授权状态不可用")
            return
        if identity.user_id != skill_user_id:
            self.context.storage.set_setting("web_user_id", "")
            self.context.storage.set_setting("web_user_name", "")
            self._set_account_status("网页账号与已授权账号不一致")
            QMessageBox.critical(
                self,
                "账号不一致",
                f"已授权账号 ID：{skill_user_id}\n网页账号 ID：{identity.user_id}",
            )
            return
        self.context.storage.set_setting("web_user_id", identity.user_id)
        self.context.storage.set_setting("web_user_name", identity.name)
        self.context.storage.set_setting("web_identity_check", "website_id")
        self._set_account_status(f"已登录：{identity.name} · 授权与网页会话均有效")

    def _unified_login_failed(self, error: Exception) -> None:
        self.account_switch_pending = False
        self.monitor_start_pending = False
        self.manual_send_pending = False
        self.manual_pending_topic_id = None
        detail = str(error)
        if isinstance(error, BrowserMembershipRequired):
            self._set_account_status("当前网页账号无权访问所选知识星球")
            QMessageBox.warning(self, "无法访问所选知识星球", detail)
            return
        self._set_account_status("登录或授权未完成")
        QMessageBox.critical(self, "知识星球登录失败", detail)

    def _unified_login_finished(self) -> None:
        if self.unified_login_thread:
            self.unified_login_thread.deleteLater()
        self.unified_login_thread = None
        if self.force_web_relogin_pending:
            self.force_web_relogin_pending = False
            QTimer.singleShot(0, self._start_forced_web_relogin)
            return
        self._finish_account_flow()

    def _start_forced_web_relogin(self) -> None:
        if self.browser_login_thread is not None or self.unified_login_thread is not None:
            return
        group_id = str(self.context.storage.get_setting("planet_id", ""))
        self.account_button.setEnabled(False)
        self.account_button.setText("等待重新登录…")
        self.switch_account_button.setEnabled(False)
        self.monitor_button.setEnabled(False)
        self._set_account_status("正在打开知识星球，请重新登录正确账号…")
        self.browser_login_thread = BrowserLoginThread(
            KnowledgePlanetBrowser(self.context.paths),
            group_id,
            force_relogin=True,
        )
        self.browser_login_thread.succeeded.connect(self._accept_web_identity)
        self.browser_login_thread.failed.connect(self._forced_web_relogin_failed)
        self.browser_login_thread.finished.connect(self._forced_web_relogin_finished)
        self.browser_login_thread.start()

    def _forced_web_relogin_failed(self, detail: str) -> None:
        self.monitor_start_pending = False
        self.manual_send_pending = False
        self.manual_pending_topic_id = None
        self._set_account_status("网页登录未完成")
        QMessageBox.critical(self, "知识星球重新登录失败", detail)

    def _forced_web_relogin_finished(self) -> None:
        if self.browser_login_thread:
            self.browser_login_thread.deleteLater()
        self.browser_login_thread = None
        if self.force_web_relogin_pending:
            self.force_web_relogin_pending = False
            QTimer.singleShot(0, self._start_forced_web_relogin)
            return
        self._finish_account_flow()

    def _finish_account_flow(self) -> None:
        self.account_button.setEnabled(True)
        self.switch_account_button.setEnabled(True)
        self.monitor_button.setEnabled(True)
        skill_user_id = str(self.context.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.context.storage.get_setting("web_user_id", ""))
        if self.monitor_start_pending and skill_user_id and web_user_id == skill_user_id:
            self.monitor_start_pending = False
            QTimer.singleShot(0, self._enable_monitor)
            return
        self.monitor_start_pending = False
        if self.manual_send_pending and skill_user_id and web_user_id == skill_user_id:
            self.manual_send_pending = False
            topic_id = self.manual_pending_topic_id
            self.manual_pending_topic_id = None
            QTimer.singleShot(0, lambda: self._start_manual_latest(topic_id))
            return
        self.manual_send_pending = False
        self.manual_pending_topic_id = None
        self.refresh_all()
        self._update_article_actions()
        if skill_user_id and self.tabs.currentIndex() == 1:
            if not self.planet_combo.count():
                QTimer.singleShot(0, self._load_planets)
            if web_user_id == skill_user_id:
                QTimer.singleShot(0, self._load_owner_posts)

    def _sync_default_group_config(self, *, only_if_missing: bool = False) -> Path | None:
        folder = default_target_group_folder()
        destination = folder / TARGET_GROUPS_FILENAME
        get_setting = getattr(self.context.storage, "get_setting", None)
        modern_routes = bool(
            callable(get_setting)
            and int(get_setting("onboarding_version", 0) or 0) >= 2
        )

        def show_backup_status(message: str, detail: str) -> None:
            if modern_routes:
                self.group_file_status.setText(
                    "规则修改后自动保存；CSV 仅用于批量导入。"
                )
                self.group_file_status.setToolTip("")
                return
            self.group_file_status.setText(message)
            self.group_file_status.setToolTip(detail)

        if only_if_missing and destination.is_file():
            show_backup_status(
                f"自动保存到：{destination}\n"
                "手工编辑后，请导入配置文件使修改生效。",
                str(destination),
            )
            return destination
        names = [group.name for group in self.context.storage.list_target_groups()]
        try:
            result = write_target_group_folder(folder, names)
        except Exception as error:
            show_backup_status(
                "群列表已保存到应用，但自动备份文件更新失败。",
                str(error),
            )
            return None
        show_backup_status(
            f"自动保存到：{result}\n"
            "手工编辑后，请导入配置文件使修改生效。",
            str(result),
        )
        return result

    def _selected_route_id(self) -> str | None:
        if not hasattr(self, "route_table"):
            return None
        row = self.route_table.currentRow()
        if row < 0:
            return None
        item = self.route_table.item(row, 0)
        value = None if item is None else item.data(Qt.UserRole)
        return None if value is None else str(value)

    def _selected_route(self):
        route_id = self._selected_route_id()
        if route_id is None:
            return None
        return next(
            (
                route
                for route in self.context.storage.list_forward_routes()
                if route.route_id == route_id
            ),
            None,
        )

    def _update_route_actions(self) -> None:
        route = self._selected_route()
        enabled = route is not None
        self.remove_group_button.setEnabled(enabled)
        self.toggle_route_button.setEnabled(enabled)
        self.validate_route_button.setEnabled(enabled)
        self.move_group_up_button.setEnabled(enabled and route.position > 0)
        same_planet = (
            []
            if route is None
            else self.context.storage.list_forward_routes(route.planet_id)
        )
        self.move_group_down_button.setEnabled(
            enabled and route.position < len(same_planet) - 1
        )
        self.toggle_route_button.setText(
            "停用选中规则" if route is not None and route.enabled else "启用选中规则"
        )

    def _add_route(self) -> None:
        if self.group_validation_thread is not None:
            self.group_validation_thread.requestInterruption()
            self.group_validation_timeout.stop()
            self.add_group_button.setText("正在停止…")
            self.add_group_button.setEnabled(False)
            return
        planet_id = self.route_planet_combo.currentData()
        name = self.group_name.text().strip()
        if not planet_id:
            QMessageBox.warning(self, "缺少知识星球", "请先在“知识星球”页保存一个监控星球。")
            return
        if not name:
            self.group_name.setFocus()
            return
        self.pending_existing_route_id = ""
        self._start_route_validation(str(planet_id), name)

    def _start_route_validation(self, planet_id: str, name: str) -> None:
        if self.send_controller.is_busy():
            QMessageBox.warning(
                self,
                "当前正在发送",
                "请等待当前发送任务完成后再验证规则。",
            )
            return
        self.pending_route_planet_id = str(planet_id)
        self.group_name.setEnabled(False)
        self.route_planet_combo.setEnabled(False)
        self.add_group_button.setText("取消验证")
        self.group_file_status.setText(f"正在微信中验证“{name}”；验证不会发送消息。")
        self.send_controller.overlay.show_automation(name)
        self.group_validation_thread = GroupValidationThread(self.context.wechat, name)
        self.group_validation_thread.succeeded_details.connect(
            self._route_validation_succeeded
        )
        self.group_validation_thread.failed.connect(self._group_validation_failed)
        self.group_validation_thread.finished.connect(self._group_validation_finished)
        self.group_validation_timeout.start()
        self.group_validation_thread.start()

    def _revalidate_selected_route(self) -> None:
        if self.group_validation_thread is not None:
            return
        route = self._selected_route()
        if route is None:
            return
        self.pending_existing_route_id = route.route_id
        self.group_name.setText(route.target_name)
        self._start_route_validation(route.planet_id, route.target_name)

    def _route_validation_succeeded(self, validation) -> None:
        self.send_controller.overlay.hide()
        self._activate_main_window()
        try:
            if self.pending_existing_route_id:
                route = self.context.storage.revalidate_forward_route(
                    self.pending_existing_route_id,
                    target_type=validation.target_type,
                    stable_key=validation.stable_key,
                )
                target = next(
                    item
                    for item in self.context.storage.list_wechat_targets()
                    if item.target_id == route.target_id
                )
                self.pending_existing_route_id = ""
                self.context.storage.set_setting("real_send_confirmation_signature", "")
                self.group_name.clear()
                self.group_file_status.setText(
                    f"已重新验证：{route.target_name}；确认后可启用这条规则。"
                )
                self.refresh_all()
                return
            option = self.available_planets.get(self.pending_route_planet_id)
            if option is None:
                raise ValueError("所选星主已不在当前账号列表中，请重新加载后再试")
            planet_name, owner_id, owner_name = option
            self.context.storage.upsert_monitored_planet(
                self.pending_route_planet_id,
                planet_name,
                owner_id,
                owner_name,
            )
            target = self.context.storage.save_wechat_target(
                validation.display_name,
                validation.target_type,
                validation_status=ValidationStatus.VALID,
                stable_key=validation.stable_key,
            )
            route = self.context.storage.add_forward_route(
                self.pending_route_planet_id,
                target.target_id,
                enabled=True,
            )
            self.context.storage.set_setting("real_send_confirmation_signature", "")
        except Exception as error:
            QMessageBox.critical(self, "规则保存失败", str(error))
            return
        self.group_name.clear()
        if route.duplicate_of_route_id:
            QMessageBox.warning(
                self,
                "发现重复规则",
                f"这条规则与 {route.duplicate_of_route_id[:8]} 重复，已标红并保持停用。",
            )
        else:
            kind = "群聊" if target.target_type is TargetType.GROUP else "个人"
            self.group_file_status.setText(
                f"已添加{kind}目标：{target.display_name}。首次真实发送前会再次确认路由清单。"
            )
        self.refresh_all()

    def _toggle_selected_route(self) -> None:
        route = self._selected_route()
        if route is None:
            return
        try:
            self.context.storage.set_forward_route_enabled(route.route_id, not route.enabled)
            self.context.storage.set_setting("real_send_confirmation_signature", "")
        except Exception as error:
            QMessageBox.warning(self, "规则无法启用", str(error))
            return
        self.refresh_all()

    def _remove_route(self) -> None:
        route = self._selected_route()
        if route is None:
            return
        answer = QMessageBox.question(
            self,
            "删除转发规则",
            f"删除“{route.planet_name} → {route.target_name}”后，等待中且尚未开始的该目标任务不会发送。\n\n继续吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.context.storage.remove_forward_route(route.route_id)
        self.context.storage.set_setting("real_send_confirmation_signature", "")
        self.refresh_all()

    def _move_route(self, offset: int) -> None:
        route_id = self._selected_route_id()
        if route_id is None:
            return
        self.context.storage.reorder_forward_route(route_id, offset)
        self.refresh_all()

    def _import_routes_csv(self) -> None:
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            "导入转发规则",
            str(Path.home()),
            "CSV 文件 (*.csv)",
        )
        if not selected:
            return
        try:
            rows = read_routes_csv(Path(selected))
        except Exception as error:
            QMessageBox.critical(self, "导入失败", str(error))
            return
        preview = "\n".join(
            f"{index}. {row.planet_name} → {row.target_name}"
            for index, row in enumerate(rows[:12], start=1)
        )
        if len(rows) > 12:
            preview += f"\n…其余 {len(rows) - 12} 条"
        answer = QMessageBox.question(
            self,
            "确认导入转发规则",
            f"将导入 {len(rows)} 条规则：\n\n{preview}\n\n"
            "导入项统一保持停用和待重新验证，不会立即发送消息。继续吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            for row in rows:
                self.context.storage.upsert_monitored_planet(
                    row.planet_id,
                    row.planet_name,
                    row.owner_id,
                    row.owner_name,
                    enabled=False,
                )
                target = self.context.storage.save_wechat_target(
                    row.target_name,
                    row.target_type,
                    validation_status=ValidationStatus.PENDING,
                )
                self.context.storage.add_forward_route(
                    row.planet_id,
                    target.target_id,
                    enabled=False,
                )
        except Exception as error:
            QMessageBox.critical(
                self,
                "导入未全部完成",
                f"已保留成功导入的停用规则；后续行停止处理。\n\n{error}",
            )
        self.group_file_status.setText("CSV 已导入；请逐条重新验证后再启用。")
        self.refresh_all()

    def _import_group_file(self) -> None:
        if self.group_import_thread is not None:
            self.group_import_outcome = "cancelled"
            self.group_import_thread.requestInterruption()
            self.group_import_timeout.stop()
            self.import_groups_button.setEnabled(False)
            self.import_groups_button.setText("正在停止…")
            self.group_file_status.setText("正在取消导入；当前目标群列表不会改变。")
            return
        if self.group_validation_thread is not None:
            QMessageBox.warning(self, "正在验证群名", "请先等待当前单个群名验证结束。")
            return
        initial = str(default_target_group_folder() / TARGET_GROUPS_FILENAME)
        selected, _selected_filter = QFileDialog.getOpenFileName(
            self,
            f"选择“{TARGET_GROUPS_FILENAME}”",
            initial,
            "文本文件 (*.txt);;所有文件 (*.*)",
        )
        if not selected:
            return
        try:
            names = read_target_group_file(Path(selected))
        except TargetGroupConfigError as error:
            QMessageBox.critical(self, "群配置无法导入", str(error))
            return
        preview = "\n".join(f"{index}. {name}" for index, name in enumerate(names, start=1))
        answer = QMessageBox.question(
            self,
            "确认导入目标群",
            f"将按以下顺序导入 {len(names)} 个群：\n\n{preview}\n\n"
            "应用会先在当前微信中逐个验证；全部通过后才替换当前目标群。"
            "任一群验证失败时，当前列表保持不变。\n\n"
            "已经排队的发送任务仍使用排队时保存的原群名。继续吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.group_import_outcome = "running"
        self.group_import_thread = GroupImportThread(self.context.wechat, names)
        self.group_import_thread.progress.connect(self._group_import_progress)
        self.group_import_thread.succeeded.connect(self._group_import_succeeded)
        self.group_import_thread.failed.connect(self._group_import_failed)
        self.group_import_thread.finished.connect(self._group_import_finished)
        self.group_import_timeout.start()
        self.refresh_all()
        self.import_groups_button.setText("取消导入")
        self.group_file_status.setText(f"准备验证 {len(names)} 个群；当前列表暂不改变。")
        self.group_import_thread.start()

    def _group_import_progress(self, detail: str) -> None:
        compact = detail if len(detail) <= 80 else detail[:79] + "…"
        self.group_file_status.setText(compact)
        self.group_file_status.setToolTip(detail)

    def _group_import_succeeded(self, names: list[str]) -> None:
        try:
            self.context.storage.replace_target_groups(names)
            self.context.storage.set_setting("real_send_confirmation_signature", "")
        except Exception as error:
            self.group_import_outcome = "failed"
            QMessageBox.critical(self, "群配置保存失败", str(error))
            return
        backup = self._sync_default_group_config()
        self.group_import_outcome = "success"
        self.group_file_status.setText(
            f"已导入并验证 {len(names)} 个群；已自动保存到：{backup}"
            if backup is not None
            else f"已导入并验证 {len(names)} 个群；自动备份文件更新失败。"
        )
        self.refresh_all()

    def _group_import_failed(self, detail: str) -> None:
        self.group_import_outcome = "failed"
        self.group_file_status.setText("导入失败；当前目标群列表没有改变。")
        QMessageBox.critical(self, "群配置验证失败", detail)

    def _group_import_finished(self) -> None:
        self.group_import_timeout.stop()
        if self.group_import_thread:
            self.group_import_thread.deleteLater()
        self.group_import_thread = None
        self.import_groups_button.setText("导入配置文件")
        if self.group_import_outcome == "cancelled":
            self.group_file_status.setText("导入已取消；当前目标群列表没有改变。")
        elif self.group_import_outcome == "timeout":
            self.group_file_status.setText("验证超时并已停止等待；当前目标群列表没有改变。")
        self.refresh_all()

    def _group_import_timed_out(self) -> None:
        if self.group_import_thread is None:
            return
        self.group_import_outcome = "timeout"
        self.group_import_thread.requestInterruption()
        self.import_groups_button.setEnabled(False)
        self.import_groups_button.setText("正在停止…")
        self.group_file_status.setText("群验证超过 2 分钟，正在停止；当前列表不会改变。")
        QMessageBox.warning(
            self,
            "群配置验证超时",
            "批量验证超过 2 分钟，已停止等待。当前目标群列表没有改变。",
        )

    def _add_group(self) -> None:
        if self.group_validation_thread is not None:
            self.group_validation_thread.requestInterruption()
            self.group_validation_timeout.stop()
            self.add_group_button.setText("正在停止…")
            self.add_group_button.setEnabled(False)
            return
        name = self.group_name.text().strip()
        if not name:
            self.group_name.setFocus()
            return
        self.group_name.setEnabled(False)
        self.add_group_button.setText("取消验证")
        self.group_validation_thread = GroupValidationThread(self.context.wechat, name)
        self.group_validation_thread.succeeded.connect(self._group_validation_succeeded)
        self.group_validation_thread.failed.connect(self._group_validation_failed)
        self.group_validation_thread.finished.connect(self._group_validation_finished)
        self.group_validation_timeout.start()
        self.group_validation_thread.start()

    def _group_validation_succeeded(self, name: str) -> None:
        try:
            self.context.storage.add_target_group(name)
        except Exception as error:
            QMessageBox.critical(self, "群验证失败", str(error))
            return
        self._sync_default_group_config()
        self.group_name.clear()
        self.refresh_all()

    def _group_validation_failed(self, detail: str) -> None:
        self.send_controller.overlay.hide()
        self._activate_main_window()
        QMessageBox.critical(self, "微信目标验证失败", detail)

    def _group_validation_finished(self) -> None:
        self.group_validation_timeout.stop()
        self.send_controller.overlay.hide()
        if self.group_validation_thread:
            self.group_validation_thread.deleteLater()
        self.group_validation_thread = None
        route_count = len(self.context.storage.list_forward_routes())
        has_planet = bool(self.context.storage.list_monitored_planets())
        self.group_name.setEnabled(route_count < 50 and has_planet)
        self.route_planet_combo.setEnabled(has_planet)
        self.add_group_button.setEnabled(route_count < 50 and has_planet)
        self.add_group_button.setText("保存并验证规则")
        self.import_groups_button.setEnabled(True)
        self.refresh_all()
        self._activate_main_window()
        self.group_name.setFocus(Qt.OtherFocusReason)

    def _group_validation_timed_out(self) -> None:
        if self.group_validation_thread is None:
            return
        self.group_validation_thread.requestInterruption()
        self.add_group_button.setEnabled(False)
        self.add_group_button.setText("正在停止…")
        QMessageBox.warning(
            self,
            "微信目标验证超时",
            "验证超过 45 秒，已停止等待。目标名称仍保留在输入框中，可在任务结束后重试。",
        )

    def _remove_group(self) -> None:
        row = self.group_list.currentRow()
        groups = self.context.storage.list_target_groups()
        if row < 0 or row >= len(groups):
            return
        group = groups[row]
        pending = self.context.storage.count_pending_for_target(group.id)
        answer = QMessageBox.question(
            self,
            "删除目标群",
            f"删除“{group.name}”将取消该群 {pending} 项未完成发送，是否继续？",
        )
        if answer != QMessageBox.Yes:
            return
        self.context.storage.remove_target_group(group.id)
        self._sync_default_group_config()
        self.refresh_all()

    def _send_test_image(self) -> None:
        answer = QMessageBox.question(
            self,
            "发送测试图",
            "测试图只会发送到当前微信账号的“文件传输助手”，不会发送到任何微信群。\n\n继续吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.send_controller.request_test_send()
        except Exception as error:
            QMessageBox.critical(self, "测试发送无法开始", str(error))

    def _confirm_first_real_send(self, target_names: list[str]) -> None:
        names = "\n".join(f"• {name}" for name in target_names)
        answer = QMessageBox.warning(
            self,
            "首次真实发送确认",
            "即将把监测到的帖子内容（正文评论长图及 PDF）按以下规则真实发送：\n\n"
            f"{names}\n\n"
            "其中可能包含一对一个人微信好友。这不是测试发送，确认路由和目标无误并开始发送吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.send_controller.confirm_real_send(target_names)
        else:
            self.send_controller.decline_real_send()
            self.refresh_all()

    def _save_group_order(self) -> None:
        groups = {group.name: group.id for group in self.context.storage.list_target_groups()}
        ordered = [groups[self.group_list.item(index).text()] for index in range(self.group_list.count())]
        self.context.storage.reorder_target_groups(ordered)
        self._sync_default_group_config()

    def _save_intervals(self) -> None:
        self.context.storage.set_setting("skill_interval", self.skill_interval.value())
        self.context.storage.set_setting("browser_interval", self.browser_interval.value())
        if self.context.storage.get_setting("monitor_enabled", False):
            WindowsTaskScheduler().install(self.skill_interval.value(), self.browser_interval.value())
        QMessageBox.information(self, "已保存", "新的检测频率已生效。")

    def _refresh_records(self) -> None:
        selected_post_id = self._selected_record_post_id()
        filter_key = str(self.record_filter.currentData() or "all")
        states = {
            "attention": (PostState.NEEDS_ATTENTION,),
            "active": (PostState.PENDING, PostState.SENDING, PostState.PAUSED),
            "complete": (PostState.COMPLETE,),
        }.get(filter_key)
        rows = self.context.storage.list_post_records(states)
        self.records.setRowCount(len(rows))
        self.records_stack.setCurrentIndex(1 if rows else 0)
        state_labels = {
            "pending": "待发送",
            "sending": "发送中",
            "paused": "已暂停",
            "needs_attention": "需要处理",
            "complete": "已完成",
            "cancelled": "已取消",
        }
        for row_index, row in enumerate(rows):
            try:
                payload = self.context.storage.get_post_payload(int(row["id"]))
                summary = self._record_summary(payload)
                source = self._record_source(payload)
            except Exception:
                summary = "内容无法读取"
                source = "未知来源"
            published_at = self._display_published_at(str(row["published_at"]))
            published_item = QTableWidgetItem(published_at)
            published_item.setData(Qt.UserRole, int(row["id"]))
            published_item.setToolTip(str(row["published_at"]))
            self.records.setItem(row_index, 0, published_item)
            self.records.setItem(row_index, 1, QTableWidgetItem(source))
            raw_state = str(row["state"])
            state_item = QTableWidgetItem(state_labels.get(raw_state, raw_state))
            state_item.setData(Qt.UserRole, raw_state)
            self.records.setItem(row_index, 2, state_item)
            self.records.setItem(row_index, 3, QTableWidgetItem(summary))
            error_item = QTableWidgetItem(str(row["error"]))
            error_item.setToolTip(str(row["error"]))
            self.records.setItem(row_index, 4, error_item)
            if selected_post_id == int(row["id"]):
                self.records.selectRow(row_index)
        self._update_record_actions()

    def _selected_record_post_id(self) -> int | None:
        row = self.records.currentRow()
        if row < 0:
            return None
        item = self.records.item(row, 0)
        return None if item is None or item.data(Qt.UserRole) is None else int(item.data(Qt.UserRole))

    def _show_selected_record(self) -> None:
        row = self.records.currentRow()
        if row >= 0:
            self._show_record_content(self.records.model().index(row, 0))

    def _update_record_actions(self) -> None:
        post_id = self._selected_record_post_id()
        self.view_record_button.setEnabled(post_id is not None)
        self.resume_record_button.setEnabled(False)
        self.mark_sent_button.setEnabled(False)
        self.resend_record_button.setEnabled(False)
        self.record_action_hint.setVisible(False)
        self.resume_record_button.setVisible(False)
        self.mark_sent_button.setVisible(False)
        self.resend_record_button.setVisible(False)
        if post_id is None:
            return
        deliveries = self.context.storage.delivery_states(post_id)
        uncertain = [item for item in deliveries if item.state is DeliveryState.UNCERTAIN]
        if uncertain:
            self.record_action_hint.setVisible(True)
            self.mark_sent_button.setEnabled(True)
            self.mark_sent_button.setVisible(True)
            self.resend_record_button.setEnabled(True)
            self.resend_record_button.setVisible(True)
            return
        state = self.context.storage.get_post_state(post_id)
        has_pages = bool(self.context.storage.post_page_paths(post_id))
        retryable = any(
            item.state in (DeliveryState.FAILED, DeliveryState.PENDING)
            for item in deliveries
        )
        can_resume = has_pages and retryable and state in (
            PostState.PAUSED,
            PostState.NEEDS_ATTENTION,
        )
        self.resume_record_button.setEnabled(can_resume)
        self.resume_record_button.setVisible(can_resume)

    def _resume_selected_record(self) -> None:
        post_id = self._selected_record_post_id()
        if post_id is None:
            return
        answer = QMessageBox.question(
            self,
            "继续发送",
            "应用会从最近一个安全检查点继续，已确认成功的内容不会重复发送。\n\n继续吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.send_controller.resume_post_from_record(post_id)
        except Exception as error:
            QMessageBox.critical(self, "无法继续发送", str(error))
            return
        self.refresh_all()

    def _resolve_selected_uncertain(self, was_sent: bool) -> None:
        post_id = self._selected_record_post_id()
        if post_id is None:
            return
        uncertain = [
            item
            for item in self.context.storage.delivery_states(post_id)
            if item.state is DeliveryState.UNCERTAIN
        ]
        if not uncertain:
            self.refresh_all()
            return
        delivery = uncertain[0]
        try:
            asset = self.context.storage.page_asset(
                delivery.post_id,
                delivery.page_index,
            )
            item_description = (
                f'PDF“{asset.display_name}”'
                if asset.media_type == "pdf"
                else f"第 {delivery.page_index + 1} 张图片"
            )
        except Exception:
            item_description = f"第 {delivery.page_index + 1} 项"
        if was_sent:
            detail = (
                f"请先在微信中确认“{delivery.target_name}”的{item_description}确实已发送。\n\n"
                "确认后会标记为成功，并继续后续任务。"
            )
            title = "标记为已发送"
        else:
            detail = (
                f"将重新发送“{delivery.target_name}”的{item_description}。\n\n"
                "如果它其实已经发出，可能产生重复消息。确认仍要重试吗？"
            )
            title = "确认未发送并重试"
        answer = QMessageBox.warning(
            self,
            title,
            detail,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.send_controller.resolve_uncertain_from_record(
                post_id,
                delivery.id,
                was_sent=was_sent,
            )
        except Exception as error:
            QMessageBox.critical(self, "无法处理待确认记录", str(error))
            return
        self.refresh_all()

    def _show_record_content(self, index) -> None:
        topic_item = self.records.item(index.row(), 0)
        if topic_item is None:
            return
        stored_post_id = topic_item.data(Qt.UserRole)
        if stored_post_id is None:
            return
        post_id = int(stored_post_id)
        try:
            payload = self.context.storage.get_post_payload(post_id)
        except Exception as error:
            QMessageBox.critical(self, "记录无法读取", str(error))
            return
        deliveries = self.context.storage.delivery_states(post_id)
        assets = self.context.storage.post_assets(post_id)
        state_labels = {
            DeliveryState.PENDING: "待发送",
            DeliveryState.SENDING: "发送中",
            DeliveryState.SENT: "已发送",
            DeliveryState.FAILED: "失败",
            DeliveryState.UNCERTAIN: "待确认",
            DeliveryState.CANCELLED: "已取消",
        }
        status_lines = []
        for item in deliveries:
            if item.page_index < len(assets) and assets[item.page_index].media_type == "pdf":
                asset_label = f"PDF：{assets[item.page_index].display_name}"
            else:
                asset_label = f"第 {item.page_index + 1} 张图片"
            status_lines.append(
                f"{item.target_name} · {asset_label} · {state_labels[item.state]}"
                + (f" · {item.error}" if item.error else "")
            )
        sent_count = sum(1 for item in deliveries if item.state is DeliveryState.SENT)
        checkpoint = f"安全检查点：已确认 {sent_count} / {len(deliveries)} 项"
        dialog = QDialog(self)
        dialog.setWindowTitle("发送记录详情")
        dialog.resize(820, 680)
        layout = QVBoxLayout(dialog)
        tabs = QTabWidget()
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setPlainText(
            f"星球：{payload.planet_name}\n"
            f"作者：{payload.owner_name}\n"
            f"发布时间：{payload.published_at}\n"
            f"主题 ID：{payload.topic_id}\n\n"
            f"{checkpoint}\n\n"
            f"{payload.text}\n\n"
            "发送明细：\n" + ("\n".join(status_lines) or "暂无")
        )
        tabs.addTab(editor, "内容与检查点")
        hierarchy = QTreeWidget()
        hierarchy.setAccessibleName("文章目标媒体三级发送记录")
        hierarchy.setHeaderLabels(["文章 / 目标 / 媒体", "类型", "状态", "重试", "说明"])
        article_node = QTreeWidgetItem(
            [
                self._record_summary(payload),
                "文章",
                str(self.context.storage.get_post_state(post_id)),
                "",
                "",
            ]
        )
        hierarchy.addTopLevelItem(article_node)
        target_nodes: dict[tuple[int, str], QTreeWidgetItem] = {}
        for item in deliveries:
            key = (item.target_order, item.target_id or item.target_name)
            target_node = target_nodes.get(key)
            if target_node is None:
                target_node = QTreeWidgetItem(
                    [
                        item.target_name,
                        "群聊" if item.target_type is TargetType.GROUP else "个人",
                        "",
                        "",
                        "",
                    ]
                )
                target_nodes[key] = target_node
                article_node.addChild(target_node)
            asset = assets[item.page_index] if item.page_index < len(assets) else None
            media_name = (
                f"PDF：{asset.display_name}"
                if asset is not None and asset.media_type == "pdf"
                else f"正文评论长图 {item.page_index + 1}"
            )
            target_node.addChild(
                QTreeWidgetItem(
                    [
                        media_name,
                        "PDF" if asset is not None and asset.media_type == "pdf" else "图片",
                        state_labels[item.state],
                        str(item.retry_count),
                        item.error or "",
                    ]
                )
            )
        article_node.setExpanded(True)
        for node in target_nodes.values():
            node.setExpanded(True)
        for column in range(5):
            hierarchy.resizeColumnToContents(column)
        tabs.addTab(hierarchy, "文章 → 目标 → 媒体")
        preview_scroll = QScrollArea()
        preview_scroll.setWidgetResizable(True)
        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        image_assets = [asset for asset in assets if asset.media_type == "image"]
        pdf_assets = [asset for asset in assets if asset.media_type == "pdf"]
        if not assets:
            preview_layout.addWidget(
                self._empty_state("暂无发送内容", "这条记录在内容准备完成前失败，不能直接从发送检查点继续。")
            )
        for page_index, asset in enumerate(image_assets):
            image = QLabel()
            image.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            image.setAccessibleName(f"发送长图第 {page_index + 1} 张")
            try:
                pixmap = QPixmap()
                if not pixmap.loadFromData(self.context.vault.read(asset.encrypted_path)):
                    raise RuntimeError("图片数据无效")
                image.setPixmap(pixmap.scaledToWidth(660, Qt.SmoothTransformation))
            except Exception as error:
                image.setText(f"第 {page_index + 1} 张长图无法读取：{error}")
                image.setWordWrap(True)
            preview_layout.addWidget(image)
        preview_layout.addStretch()
        preview_scroll.setWidget(preview)
        if image_assets or not assets:
            tabs.addTab(preview_scroll, f"最终长图（{len(image_assets)}）")
        if pdf_assets:
            pdf_widget = QWidget()
            pdf_layout = QVBoxLayout(pdf_widget)
            pdf_layout.setContentsMargins(18, 18, 18, 18)
            pdf_layout.setSpacing(12)
            explanation = QLabel("发送时会先发送正文评论长图，再把以下 PDF 按顺序发送到目标。")
            explanation.setObjectName("hintText")
            explanation.setWordWrap(True)
            pdf_layout.addWidget(explanation)
            for file_index, asset in enumerate(pdf_assets, start=1):
                item = QLabel(
                    f"{file_index}. {asset.display_name}  ·  "
                    f"{self._format_byte_size(asset.byte_size)}"
                )
                item.setWordWrap(True)
                item.setTextInteractionFlags(Qt.TextSelectableByMouse)
                pdf_layout.addWidget(item)
            pdf_layout.addStretch()
            tabs.addTab(pdf_widget, f"PDF 附件（{len(pdf_assets)}）")
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        layout.addWidget(tabs)
        layout.addWidget(close, alignment=Qt.AlignRight)
        dialog.exec()

    def _export_diagnostics(self) -> None:
        answer = QMessageBox.question(
            self,
            "预览诊断包内容",
            "将包含：\n"
            "• 应用版本、Windows 与 Python 版本\n"
            "• 是否已配置星球/账号/目标群（仅布尔值和数量）\n"
            "• 发送状态计数与 Windows 任务计划状态\n"
            "• 最近 5 个应用日志文件\n\n"
            "不会包含：帖子正文、长图、群名、账号 ID、Cookie、密码或 Token。\n\n"
            "诊断包只保存到你选择的位置，不会自动上传。继续导出吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        default_name = "星球转发助手-诊断包.zip"
        selected, _ = QFileDialog.getSaveFileName(self, "导出诊断包", default_name, "ZIP 文件 (*.zip)")
        if not selected:
            return
        try:
            result = export_diagnostics(self.context.paths, self.context.storage, selected)
        except Exception as error:
            QMessageBox.critical(self, "导出失败", str(error))
            return
        QMessageBox.information(
            self,
            "导出完成",
            f"已保存到：\n{result}\n\n诊断包不含帖子正文、图片、群名、账号 ID 或登录凭据。",
        )

    def _show_overlay_detail(self, detail: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("完整错误详情")
        dialog.resize(620, 380)
        layout = QVBoxLayout(dialog)
        explanation = QLabel("以下是完整信息。可复制后用于排查；发送记录中仍保留对应检查点。")
        explanation.setObjectName("hintText")
        explanation.setWordWrap(True)
        editor = QPlainTextEdit(detail)
        editor.setReadOnly(True)
        open_records = QPushButton("打开待处理记录")
        open_records.setObjectName("primaryButton")
        open_records.clicked.connect(lambda: (dialog.accept(), self._open_attention_records()))
        close = QPushButton("关闭")
        close.clicked.connect(dialog.reject)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(close)
        actions.addWidget(open_records)
        layout.addWidget(explanation)
        layout.addWidget(editor, 1)
        layout.addLayout(actions)
        dialog.exec()

    def _open_attention_records(self) -> None:
        self.tabs.setCurrentIndex(3)
        index = self.record_filter.findData("attention")
        if index >= 0:
            self.record_filter.setCurrentIndex(index)
        self.records.setFocus(Qt.OtherFocusReason)

    def _show_about(self) -> None:
        QMessageBox.information(
            self,
            f"关于{APP_NAME}",
            f"{APP_NAME} {VERSION}\n测试版本有效期至 {BUILD_EXPIRES_ON}\n\n"
            "第三方桌面自动化工具，与知识星球、微信及其运营主体无隶属或官方合作关系。\n\n"
            "知识星球授权组件按其随附许可证使用；诊断包和发送数据仅保存在本机。",
        )
