from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QPushButton, QWidget

from xingqiu_forwarder.browser import (
    BrowserMembershipRequired,
    ExtractedPost,
    SourceFile,
    WebIdentity,
)
from xingqiu_forwarder.models import DeliveryState, PostPayload, PostState
from xingqiu_forwarder.pipeline import ManualPostPreparation, PreparedFile
from xingqiu_forwarder.renderer import RenderedPage
from xingqiu_forwarder.target_group_config import (
    TARGET_GROUPS_FILENAME,
    read_target_group_folder,
    write_target_group_folder,
)
from xingqiu_forwarder.ui.main_window import MainWindow
from xingqiu_forwarder.ui.browser_workers import UnifiedLoginResult
from xingqiu_forwarder.zsxq_cli import ZsxqIdentity


class _Storage:
    def __init__(self) -> None:
        self.settings = {
            "monitor_enabled": False,
            "planet_id": "group-1",
            "planet_name": "测试星球",
            "owner_id": "owner-1",
            "owner_name": "星主",
            "skill_user_id": "user-1",
            "web_user_id": "",
        }

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def list_target_groups(self):
        return [SimpleNamespace(name="测试群")]


def test_default_group_config_sync_writes_current_order(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "自动备份"
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.default_target_group_folder",
        lambda: folder,
    )
    status = Mock()
    window = SimpleNamespace(
        context=SimpleNamespace(
            storage=SimpleNamespace(
                list_target_groups=lambda: [
                    SimpleNamespace(name="群二"),
                    SimpleNamespace(name="群一"),
                ]
            )
        ),
        group_file_status=status,
    )

    result = MainWindow._sync_default_group_config(window)

    assert result == folder / "目标微信群.txt"
    assert read_target_group_folder(folder) == ["群二", "群一"]
    assert "自动保存到" in status.setText.call_args.args[0]


def test_startup_sync_preserves_manual_file_edits(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "自动备份"
    write_target_group_folder(folder, ["文件中手工修改的群"])
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.default_target_group_folder",
        lambda: folder,
    )
    window = SimpleNamespace(
        context=SimpleNamespace(
            storage=SimpleNamespace(
                list_target_groups=lambda: [SimpleNamespace(name="应用中的旧群")]
            )
        ),
        group_file_status=Mock(),
    )

    MainWindow._sync_default_group_config(window, only_if_missing=True)

    assert read_target_group_folder(folder) == ["文件中手工修改的群"]


def test_modern_routes_hide_legacy_text_backup_hint(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "自动备份"
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.default_target_group_folder",
        lambda: folder,
    )
    status = Mock()
    window = SimpleNamespace(
        context=SimpleNamespace(
            storage=SimpleNamespace(
                get_setting=lambda key, default=None: 2
                if key == "onboarding_version"
                else default,
                list_target_groups=lambda: [],
            )
        ),
        group_file_status=status,
    )

    MainWindow._sync_default_group_config(window)

    assert status.setText.call_args.args[0] == "规则修改后自动保存；CSV 仅用于批量导入。"
    status.setToolTip.assert_called_with("")


def test_import_config_file_opens_text_file_picker_at_default_file(
    tmp_path: Path, monkeypatch
) -> None:
    folder = tmp_path / "自动备份"
    selected_file = folder / TARGET_GROUPS_FILENAME
    picker = Mock(return_value=(str(selected_file), "文本文件 (*.txt)"))
    reader = Mock(return_value=["文件中的群"])
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.default_target_group_folder",
        lambda: folder,
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", picker)
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.read_target_group_file", reader
    )
    monkeypatch.setattr(QMessageBox, "question", Mock(return_value=QMessageBox.No))
    window = SimpleNamespace(group_import_thread=None, group_validation_thread=None)

    MainWindow._import_group_file(window)

    assert picker.call_args.args[1:] == (
        f"选择“{TARGET_GROUPS_FILENAME}”",
        str(selected_file),
        "文本文件 (*.txt);;所有文件 (*.*)",
    )
    reader.assert_called_once_with(selected_file)


def test_start_monitor_automatically_runs_missing_web_validation() -> None:
    storage = _Storage()
    storage.list_forward_routes = lambda: [SimpleNamespace(enabled=True)]
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        monitor_start_pending=False,
        monitor_button=Mock(),
        tabs=Mock(),
        _set_status=Mock(),
        _start_unified_login=Mock(),
        _enable_monitor=Mock(),
        refresh_all=Mock(),
    )

    MainWindow._toggle_monitor(window)

    assert window.monitor_start_pending is True
    window.monitor_button.setEnabled.assert_called_once_with(False)
    window.tabs.setCurrentIndex.assert_called_once_with(1)
    window._set_status.assert_called_once_with("正在验证知识星球访问权限")
    window._start_unified_login.assert_called_once_with()
    window._enable_monitor.assert_not_called()


def test_enable_monitor_initializes_owner_topic_baseline_before_scheduling(
    monkeypatch,
) -> None:
    storage = _Storage()
    storage.settings.update(
        {
            "known_topic_ids": ["old-topic"],
            "owner_topic_baseline": None,
            "skill_interval": 2,
            "browser_interval": 1,
        }
    )
    zsxq = Mock()
    browser = Mock()
    browser.discover_owner_topics.return_value = [
        SimpleNamespace(topic_id="newest-topic"),
        SimpleNamespace(topic_id="old-topic"),
    ]
    browser_factory = Mock(return_value=browser)
    scheduler = Mock()
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.WindowsTaskScheduler",
        Mock(return_value=scheduler),
    )
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.KnowledgePlanetBrowser", browser_factory
    )
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage, zsxq=zsxq, paths=Path("data")),
        refresh_all=Mock(),
    )

    MainWindow._enable_monitor(window)

    browser.discover_owner_topics.assert_called_once()
    assert storage.settings["owner_topic_baseline"] == [
        "newest-topic",
        "old-topic",
    ]
    assert storage.settings["known_topic_ids"] == ["old-topic", "newest-topic"]
    assert storage.settings["known_topic_baseline_initialized"] is True
    assert storage.settings["owner_topic_observed_scope"]["account_id"] == "user-1"
    assert storage.settings["owner_topic_observed_scope"]["group_id"] == "group-1"
    assert storage.settings["owner_topic_observed_scope"]["topic_ids"] == [
        "newest-topic",
        "old-topic",
    ]
    assert storage.settings["monitor_enabled"] is True
    scheduler.install.assert_called_once_with(2, 1)


def test_enable_monitor_uses_web_fallback_when_cli_skill_is_disabled(monkeypatch) -> None:
    storage = _Storage()
    storage.settings.update(
        {
            "known_topic_ids": ["old-topic"],
            "owner_topic_baseline": None,
            "skill_interval": 2,
            "browser_interval": 1,
        }
    )
    zsxq = Mock()
    zsxq.owner_topic_ids.side_effect = RuntimeError(
        "error: get_group_topics: MCP tool error: skill permission is not enabled"
    )
    scheduler = Mock()
    browser = Mock()
    browser.discover_owner_topics.return_value = [SimpleNamespace(topic_id="web-topic")]
    browser_factory = Mock(return_value=browser)
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.KnowledgePlanetBrowser",
        browser_factory,
    )
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.WindowsTaskScheduler",
        Mock(return_value=scheduler),
    )
    window = SimpleNamespace(
        context=SimpleNamespace(
            storage=storage,
            zsxq=zsxq,
            paths=Path("browser-profile"),
        ),
        refresh_all=Mock(),
    )

    MainWindow._enable_monitor(window)

    browser_factory.assert_called_once_with(window.context.paths, cli=zsxq)
    browser.discover_owner_topics.assert_called_once_with(
        group_id="group-1",
        group_name=storage.settings["planet_name"],
        owner_id="owner-1",
        owner_name=storage.settings["owner_name"],
        limit=30,
    )
    assert storage.settings["owner_topic_baseline"] == ["web-topic"]
    assert storage.settings["known_topic_ids"] == ["old-topic", "web-topic"]
    assert storage.settings["monitor_enabled"] is True
    scheduler.install.assert_called_once_with(2, 1)


def test_enable_monitor_stays_paused_when_topic_baseline_cannot_be_read(
    monkeypatch,
) -> None:
    storage = _Storage()
    storage.settings["owner_topic_baseline"] = None
    zsxq = Mock()
    browser = Mock()
    browser.discover_owner_topics.side_effect = RuntimeError("网络暂不可用")
    critical = Mock()
    scheduler = Mock()
    monkeypatch.setattr(QMessageBox, "critical", critical)
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.WindowsTaskScheduler",
        Mock(return_value=scheduler),
    )
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.KnowledgePlanetBrowser",
        Mock(return_value=browser),
    )
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage, zsxq=zsxq, paths=Path("data")),
        refresh_all=Mock(),
    )

    MainWindow._enable_monitor(window)

    assert storage.settings["monitor_enabled"] is False
    scheduler.install.assert_not_called()
    critical.assert_called_once()


def test_unverifiable_web_account_is_accepted_from_group_access_without_prompt() -> None:
    storage = _Storage()
    storage.settings.update(
        {
            "skill_user_name": "测试用户",
            "web_user_id": "stale-user",
            "web_user_name": "旧账号",
            "web_identity_check": "website_id",
        }
    )
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        force_web_relogin_pending=False,
        _set_account_status=Mock(),
    )
    MainWindow._accept_web_identity(window, WebIdentity("", ""))

    assert window.force_web_relogin_pending is False
    assert storage.settings["web_user_id"] == "user-1"
    assert storage.settings["web_user_name"] == "测试用户"
    assert storage.settings["web_identity_check"] == "group_access"
    window._set_account_status.assert_called_once_with(
        "网页登录有效 · 所选星球访问正常"
    )


def test_missing_web_confirmation_does_not_force_web_relogin() -> None:
    assert not MainWindow._should_force_web_relogin(switch_account=False)


def test_switch_account_is_the_only_flow_that_forces_web_relogin() -> None:
    assert MainWindow._should_force_web_relogin(switch_account=True)


def test_save_flow_starts_with_silent_web_session_check(monkeypatch) -> None:
    created = {}

    class _Thread:
        def __init__(self, browser, cli, group_id, **kwargs) -> None:
            created.update(
                browser=browser,
                cli=cli,
                group_id=group_id,
                kwargs=kwargs,
            )
            self.progress = SimpleNamespace(connect=Mock())
            self.succeeded = SimpleNamespace(connect=Mock())
            self.failed = SimpleNamespace(connect=Mock())
            self.finished = SimpleNamespace(connect=Mock())
            self.start = Mock()

    browser = object()
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.KnowledgePlanetBrowser",
        lambda _paths: browser,
    )
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.UnifiedLoginThread",
        _Thread,
    )
    window = SimpleNamespace(
        unified_login_thread=None,
        browser_login_thread=None,
        context=SimpleNamespace(storage=_Storage(), paths=object(), zsxq=object()),
        account_button=Mock(),
        switch_account_button=Mock(),
        _set_account_status=Mock(),
        _should_force_web_relogin=MainWindow._should_force_web_relogin,
        _unified_login_succeeded=Mock(),
        _unified_login_failed=Mock(),
        _unified_login_finished=Mock(),
    )

    MainWindow._start_unified_login(window)

    assert created["group_id"] == "group-1"
    assert created["kwargs"] == {
        "force_web_relogin": False,
        "switch_account": False,
        "previous_user_id": "",
    }
    window.account_button.setText.assert_called_once_with("正在检查…")
    window.unified_login_thread.start.assert_called_once_with()


def test_membership_failure_is_not_reported_as_login_failure(monkeypatch) -> None:
    warning = Mock()
    critical = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    monkeypatch.setattr(QMessageBox, "critical", critical)
    window = SimpleNamespace(
        account_switch_pending=True,
        monitor_start_pending=True,
        manual_send_pending=True,
        manual_pending_topic_id="topic-1",
        _set_account_status=Mock(),
    )
    error = BrowserMembershipRequired("已登录，但需要付费加入")

    MainWindow._unified_login_failed(window, error)

    window._set_account_status.assert_called_once_with(
        "当前网页账号无权访问所选知识星球"
    )
    warning.assert_called_once_with(window, "无法访问所选知识星球", str(error))
    critical.assert_not_called()


def test_skill_authorization_without_web_identity_is_not_reported_as_logged_in(
    monkeypatch,
) -> None:
    information = Mock()
    monkeypatch.setattr(QMessageBox, "information", information)
    storage = _Storage()
    window = SimpleNamespace(
        account_switch_pending=False,
        context=SimpleNamespace(storage=storage),
        _set_account_status=Mock(),
        _load_planets=Mock(),
    )

    MainWindow._unified_login_succeeded(
        window,
        UnifiedLoginResult(ZsxqIdentity("user-2", "新用户"), None),
    )

    window._set_account_status.assert_called_once_with(
        "授权已完成：新用户 · 网页账号尚待选择星球后确认"
    )
    information.assert_not_called()


def test_account_switch_preserves_current_selection_until_new_identity_is_verified(
    monkeypatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "warning", Mock(return_value=QMessageBox.Yes))
    storage = _Storage()
    clear_selection = Mock()
    window = SimpleNamespace(
        unified_login_thread=None,
        browser_login_thread=None,
        context=SimpleNamespace(storage=storage),
        account_switch_previous_user_id="",
        account_switch_previous_user_name="",
        account_switch_pending=False,
        _clear_account_selection=clear_selection,
        refresh_all=Mock(),
        _start_unified_login=Mock(),
    )

    MainWindow._start_account_switch(window)

    clear_selection.assert_not_called()
    assert storage.settings["planet_id"] == "group-1"
    assert window.account_switch_pending is True
    window._start_unified_login.assert_called_once_with(switch_account=True)


def test_verified_account_switch_clears_old_selection_before_saving_new_identity() -> None:
    storage = _Storage()
    window = SimpleNamespace(
        account_switch_pending=True,
        context=SimpleNamespace(storage=storage),
        _clear_account_selection=Mock(),
        _set_account_status=Mock(),
        _load_planets=Mock(),
        account_hint=Mock(),
    )

    MainWindow._unified_login_succeeded(
        window,
        UnifiedLoginResult(ZsxqIdentity("user-2", "新用户"), None),
    )

    window._clear_account_selection.assert_called_once_with()
    assert storage.settings["skill_user_id"] == "user-2"
    assert window.account_switch_pending is False


def test_validation_failure_returns_focus_to_application(monkeypatch) -> None:
    critical = Mock()
    monkeypatch.setattr(QMessageBox, "critical", critical)
    window = SimpleNamespace(
        _activate_main_window=Mock(),
        send_controller=SimpleNamespace(overlay=Mock()),
    )

    MainWindow._group_validation_failed(window, "瞬时错误")

    window._activate_main_window.assert_called_once_with()
    window.send_controller.overlay.hide.assert_called_once_with()
    critical.assert_called_once()


def test_route_validation_shows_blocking_overlay_before_worker_starts(monkeypatch) -> None:
    created = {}

    class _Signal:
        def connect(self, callback) -> None:
            self.callback = callback

    class _Thread:
        def __init__(self, wechat, name) -> None:
            created["wechat"] = wechat
            created["name"] = name
            self.succeeded_details = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.start = Mock()

    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.GroupValidationThread",
        _Thread,
    )
    overlay = Mock()
    window = SimpleNamespace(
        send_controller=SimpleNamespace(is_busy=lambda: False, overlay=overlay),
        context=SimpleNamespace(wechat=object()),
        pending_route_planet_id="",
        group_name=Mock(),
        route_planet_combo=Mock(),
        add_group_button=Mock(),
        group_file_status=Mock(),
        group_validation_thread=None,
        group_validation_timeout=Mock(),
        _route_validation_succeeded=Mock(),
        _group_validation_failed=Mock(),
        _group_validation_finished=Mock(),
    )

    MainWindow._start_route_validation(window, "planet-1", "测试群")

    overlay.show_automation.assert_called_once_with("测试群")
    assert created["name"] == "测试群"
    window.group_validation_timeout.start.assert_called_once_with()
    window.group_validation_thread.start.assert_called_once_with()


def test_validation_finished_restores_csv_import_availability() -> None:
    storage = SimpleNamespace(
        list_forward_routes=lambda: [],
        list_monitored_planets=lambda: [],
    )
    window = SimpleNamespace(
        group_validation_timeout=Mock(),
        group_validation_thread=None,
        context=SimpleNamespace(storage=storage),
        group_name=Mock(),
        route_planet_combo=Mock(),
        add_group_button=Mock(),
        import_groups_button=Mock(),
        send_controller=SimpleNamespace(overlay=Mock()),
        refresh_all=Mock(),
        _activate_main_window=Mock(),
    )

    MainWindow._group_validation_finished(window)

    window.import_groups_button.setEnabled.assert_called_once_with(True)
    window.refresh_all.assert_called_once_with()
    window._activate_main_window.assert_called_once_with()


def test_article_title_uses_first_nonempty_line_and_truncates() -> None:
    post = ExtractedPost(
        PostPayload(
            topic_id="topic-1",
            planet_id="planet-1",
            planet_name="测试星球",
            owner_id="owner-1",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="\n  " + "标题" * 30 + "\n第二行",
        ),
        (),
        (),
    )

    title = MainWindow._article_title(post)

    assert title == "标题" * 24 + "…"


def test_article_title_labels_image_only_post() -> None:
    post = ExtractedPost(
        PostPayload(
            topic_id="topic-1",
            planet_id="planet-1",
            planet_name="测试星球",
            owner_id="owner-1",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="",
        ),
        ("https://example.com/image.jpg",),
        (),
    )

    assert MainWindow._article_title(post) == "图片帖子"


def test_article_title_uses_pdf_filename_when_text_is_empty() -> None:
    post = ExtractedPost(
        PostPayload(
            topic_id="topic-1",
            planet_id="planet-1",
            planet_name="测试星球",
            owner_id="owner-1",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="",
        ),
        (),
        (),
        (SourceFile("file-1", "行业报告.pdf"),),
    )

    assert MainWindow._article_title(post) == "行业报告.pdf"


def test_record_summary_uses_first_nonempty_line_without_hover_copy() -> None:
    payload = PostPayload(
        topic_id="topic-1",
        planet_id="planet-1",
        planet_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        published_at="2026-07-29T12:00:00+08:00",
        text="\n  第一行   有多余空格  \n第二行",
    )

    assert MainWindow._record_summary(payload) == "第一行 有多余空格"


def test_record_summary_uses_pdf_name_then_image_fallback() -> None:
    pdf_payload = PostPayload(
        topic_id="topic-1",
        planet_id="planet-1",
        planet_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        published_at="2026-07-29T12:00:00+08:00",
        text="",
        source_files=[{"name": "行业报告.pdf"}],
    )
    image_payload = PostPayload(
        topic_id="topic-2",
        planet_id="planet-1",
        planet_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        published_at="2026-07-29T12:00:00+08:00",
        text="",
        source_images=["https://example.com/image.jpg"],
    )

    assert MainWindow._record_summary(pdf_payload) == "行业报告.pdf"
    assert MainWindow._record_summary(image_payload) == "图片帖子"


def test_record_source_combines_planet_and_owner() -> None:
    payload = PostPayload(
        topic_id="topic-1",
        planet_id="planet-1",
        planet_name="AI探索俱乐部",
        owner_id="owner-1",
        owner_name="兰进城",
        published_at="2026-07-29T12:00:00+08:00",
        text="正文",
    )

    assert MainWindow._record_source(payload) == "AI探索俱乐部 · 兰进城"


def test_save_current_planet_refreshes_articles_without_resetting_configuration() -> None:
    storage = _Storage()
    storage.settings["web_user_id"] = "user-1"
    group = SimpleNamespace(
        group_id="group-1",
        name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
    )
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        planet_combo=SimpleNamespace(currentData=lambda: group),
        planet_list_load_failed=False,
        _load_owner_posts=Mock(),
        _start_unified_login=Mock(),
    )

    MainWindow._save_planet(window)

    window._load_owner_posts.assert_called_once_with(force_full=True)
    window._start_unified_login.assert_not_called()
    assert storage.settings["planet_id"] == "group-1"
    assert "known_topic_ids" not in storage.settings


def test_save_new_planet_loads_from_official_cli_without_web_validation() -> None:
    storage = _Storage()
    storage.settings.update(
        {
            "web_user_id": "user-1",
            "web_user_name": "测试用户",
            "web_identity_check": "website_id",
        }
    )
    group = SimpleNamespace(
        group_id="group-2",
        name="新星球",
        owner_id="owner-2",
        owner_name="新星主",
    )
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        planet_combo=SimpleNamespace(currentData=lambda: group),
        planet_list_load_failed=False,
        owner_posts={},
        article_table=Mock(),
        article_status=Mock(),
        refresh_all=Mock(),
        _start_unified_login=Mock(),
        _load_owner_posts=Mock(),
    )

    MainWindow._save_planet(window)

    assert storage.settings["planet_id"] == "group-2"
    assert storage.settings["web_user_id"] == "user-1"
    assert storage.settings["web_user_name"] == "测试用户"
    assert storage.settings["web_identity_check"] == "website_id"
    window.article_status.setText.assert_called_once_with(
        "正在通过知识星球授权加载文章…"
    )
    window._load_owner_posts.assert_called_once_with(force_full=True)
    window._start_unified_login.assert_not_called()


def test_combined_button_refreshes_saved_planet_when_list_is_not_loaded() -> None:
    storage = _Storage()
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        planet_combo=SimpleNamespace(currentData=lambda: None),
        planet_list_load_failed=False,
        _load_owner_posts=Mock(),
    )

    MainWindow._save_planet(window)

    window._load_owner_posts.assert_called_once_with(force_full=True)


def test_planet_button_distinguishes_current_planet_from_new_selection() -> None:
    storage = _Storage()
    button = Mock()
    current = SimpleNamespace(group_id="group-1")
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        planet_combo=SimpleNamespace(currentData=lambda: current),
        save_planet_button=button,
    )

    MainWindow._update_planet_save_button(window)
    button.setText.assert_called_with("完整刷新文章")

    current.group_id = "group-2"
    MainWindow._update_planet_save_button(window)
    button.setText.assert_called_with("保存并加载文章")


def test_article_update_failure_keeps_visible_cached_list() -> None:
    status = Mock()
    window = SimpleNamespace(
        owner_posts={"topic-1": object()},
        article_status=status,
    )

    MainWindow._owner_posts_failed(window, "网络暂不可用")

    status.setText.assert_called_once_with(
        "显示上次缓存 · 更新检查失败，可稍后重试"
    )
    status.setToolTip.assert_called_once_with("网络暂不可用")


def test_logged_in_account_shows_only_switch_account_action() -> None:
    storage = _Storage()
    storage.settings.update(
        {
            "skill_user_name": "测试用户",
            "web_user_id": "user-1",
            "web_identity_check": "website_id",
        }
    )
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        account_hint=Mock(),
        switch_account_button=Mock(),
        account_button=Mock(),
        _set_account_status=Mock(),
    )

    MainWindow._refresh_account_status(window)

    window.switch_account_button.setVisible.assert_called_once_with(True)
    window.account_button.setVisible.assert_called_once_with(False)
    window._set_account_status.assert_called_once_with(
        "已登录：测试用户 · 授权与网页会话均有效"
    )


def test_entering_knowledge_tab_automatically_loads_planets(monkeypatch) -> None:
    storage = _Storage()
    storage.settings["web_user_id"] = "user-1"
    window = SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        article_table=SimpleNamespace(rowCount=lambda: 0),
        owner_posts_thread=None,
        planet_combo=SimpleNamespace(count=lambda: 0),
        _load_planets=Mock(),
        _load_owner_posts=Mock(),
    )
    monkeypatch.setattr(
        "xingqiu_forwarder.ui.main_window.QTimer.singleShot",
        lambda _delay, callback: callback(),
    )

    MainWindow._tab_changed(window, 1)

    window._load_planets.assert_called_once_with()
    window._load_owner_posts.assert_called_once_with()


def test_planet_auto_load_failure_exposes_single_retry_action() -> None:
    window = SimpleNamespace(
        planet_list_load_failed=False,
        owner_detail=Mock(),
        save_planet_button=Mock(),
    )

    MainWindow._planet_list_failed(window, "网络暂不可用")

    assert window.planet_list_load_failed is True
    window.owner_detail.setText.assert_called_once_with(
        "星球列表自动加载失败：网络暂不可用"
    )
    window.save_planet_button.setEnabled.assert_called_once_with(True)
    window.save_planet_button.setText.assert_called_once_with("重新加载星球")


def _record_action_window(deliveries, state: PostState, has_pages: bool = True):
    storage = SimpleNamespace(
        delivery_states=Mock(return_value=deliveries),
        get_post_state=Mock(return_value=state),
        post_page_paths=Mock(return_value=[Path("page.bin")] if has_pages else []),
    )
    return SimpleNamespace(
        context=SimpleNamespace(storage=storage),
        _selected_record_post_id=lambda: 7,
        view_record_button=Mock(),
        record_action_hint=Mock(),
        resume_record_button=Mock(),
        mark_sent_button=Mock(),
        resend_record_button=Mock(),
    )


def test_completed_record_hides_all_recovery_actions() -> None:
    window = _record_action_window([], PostState.COMPLETE)

    MainWindow._update_record_actions(window)

    window.view_record_button.setEnabled.assert_called_once_with(True)
    window.record_action_hint.setVisible.assert_called_once_with(False)
    assert window.resume_record_button.setVisible.call_args_list[-1].args == (False,)
    window.mark_sent_button.setVisible.assert_called_once_with(False)
    window.resend_record_button.setVisible.assert_called_once_with(False)


def test_retryable_record_shows_only_continue_action() -> None:
    deliveries = [SimpleNamespace(state=DeliveryState.FAILED)]
    window = _record_action_window(deliveries, PostState.NEEDS_ATTENTION)

    MainWindow._update_record_actions(window)

    assert window.resume_record_button.setVisible.call_args_list[-1].args == (True,)
    window.resume_record_button.setEnabled.assert_called_with(True)
    window.record_action_hint.setVisible.assert_called_once_with(False)
    window.mark_sent_button.setVisible.assert_called_once_with(False)
    window.resend_record_button.setVisible.assert_called_once_with(False)


def test_uncertain_record_shows_confirmation_prompt_and_two_choices() -> None:
    deliveries = [SimpleNamespace(state=DeliveryState.UNCERTAIN)]
    window = _record_action_window(deliveries, PostState.NEEDS_ATTENTION)

    MainWindow._update_record_actions(window)

    assert window.record_action_hint.setVisible.call_args_list[-1].args == (True,)
    assert window.mark_sent_button.setVisible.call_args_list[-1].args == (True,)
    assert window.resend_record_button.setVisible.call_args_list[-1].args == (True,)
    window.mark_sent_button.setEnabled.assert_called_with(True)
    window.resend_record_button.setEnabled.assert_called_with(True)
    window.resume_record_button.setVisible.assert_called_once_with(False)


def _manual_preparation() -> ManualPostPreparation:
    return ManualPostPreparation(
        payload=PostPayload(
            topic_id="topic-1",
            planet_id="planet-1",
            planet_name="测试星球",
            owner_id="owner-1",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="测试文章",
        ),
        queue_topic_id="topic-1",
        pages=(
            RenderedPage(
                encrypted_path=Path("preview.enc"),
                width=1,
                height=1,
                page_index=0,
                page_count=1,
            ),
        ),
    )


def test_preview_dialog_offers_direct_send_to_groups(qtbot) -> None:
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    host = QWidget()
    qtbot.addWidget(host)
    host.context = SimpleNamespace(
        storage=SimpleNamespace(
            list_target_groups=lambda: [SimpleNamespace(name="测试群")]
        ),
        vault=SimpleNamespace(read=lambda _path: png),
    )
    host.send_controller = SimpleNamespace(is_busy=lambda: False)
    host._display_published_at = MainWindow._display_published_at
    observed = {}

    def click_send() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
        observed["buttons"] = set(buttons)
        observed["enabled"] = buttons["发送图片到群"].isEnabled()
        buttons["发送图片到群"].click()

    QTimer.singleShot(0, click_send)
    result = MainWindow._show_generated_preview(host, _manual_preparation())

    assert result is True
    assert observed == {
        "buttons": {"完成预览", "发送图片到群"},
        "enabled": True,
    }


def test_pdf_preview_lists_attachment_and_only_offers_pdf_send(qtbot) -> None:
    host = QWidget()
    qtbot.addWidget(host)
    host.context = SimpleNamespace(
        storage=SimpleNamespace(
            list_target_groups=lambda: [SimpleNamespace(name="测试群")]
        ),
        vault=SimpleNamespace(),
    )
    host.send_controller = SimpleNamespace(is_busy=lambda: False)
    host._display_published_at = MainWindow._display_published_at
    host._format_byte_size = MainWindow._format_byte_size
    preparation = ManualPostPreparation(
        payload=_manual_preparation().payload,
        queue_topic_id="topic-1#manual#pdf",
        pages=(),
        files=(
            PreparedFile(Path("report.enc"), "行业报告.pdf", 2 * 1024 * 1024),
        ),
    )
    observed = {}

    def inspect_and_send() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
        labels = [label.text() for label in dialog.findChildren(QWidget) if hasattr(label, "text")]
        observed["buttons"] = set(buttons)
        observed["has_pdf"] = any("行业报告.pdf" in text for text in labels)
        observed["has_mode"] = any("只发送下列 PDF" in text for text in labels)
        buttons["发送 PDF 到群"].click()

    QTimer.singleShot(0, inspect_and_send)
    result = MainWindow._show_generated_preview(host, preparation)

    assert result is True
    assert observed == {
        "buttons": {"完成预览", "发送 PDF 到群"},
        "has_pdf": True,
        "has_mode": True,
    }


def test_preview_send_reuses_generated_images() -> None:
    storage = _Storage()
    window = SimpleNamespace(
        manual_preview_only=True,
        context=SimpleNamespace(storage=storage),
        _show_generated_preview=Mock(return_value=True),
        _confirm_and_enqueue_manual_send=Mock(),
        _discard_manual_preparation=Mock(),
        _set_status=Mock(),
        refresh_all=Mock(),
    )
    preparation = _manual_preparation()

    MainWindow._manual_latest_succeeded(window, preparation)

    window._confirm_and_enqueue_manual_send.assert_called_once_with(preparation)
    window._discard_manual_preparation.assert_not_called()
    assert storage.settings["preview_completed_topic_id"] == "topic-1"


def test_finishing_preview_without_send_discards_generated_images() -> None:
    window = SimpleNamespace(
        manual_preview_only=True,
        context=SimpleNamespace(storage=_Storage()),
        _show_generated_preview=Mock(return_value=False),
        _confirm_and_enqueue_manual_send=Mock(),
        _discard_manual_preparation=Mock(),
        _set_status=Mock(),
        refresh_all=Mock(),
    )
    preparation = _manual_preparation()

    MainWindow._manual_latest_succeeded(window, preparation)

    window._confirm_and_enqueue_manual_send.assert_not_called()
    window._discard_manual_preparation.assert_called_once_with(preparation)
