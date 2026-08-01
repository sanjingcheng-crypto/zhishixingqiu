from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject, Signal

from xingqiu_forwarder.models import TargetType
from xingqiu_forwarder.paths import AppPaths
from xingqiu_forwarder.security import EncryptedFileVault, PlaintextProtector
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.ui.main_window import MainWindow
from xingqiu_forwarder.ui.overlay import SendOverlay
from xingqiu_forwarder.zsxq_cli import ZsxqGroup


class StubController(QObject):
    status_changed = Signal(str)
    records_changed = Signal()
    focus_requested = Signal()
    real_send_confirmation_required = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self.overlay = SendOverlay()

    @staticmethod
    def is_busy() -> bool:
        return False


def paths(root: Path) -> AppPaths:
    value = AppPaths(
        root=root,
        database=root / "state.db",
        logs=root / "logs",
        records=root / "records",
        browser_profile=root / "browser",
        temporary=root / "temp",
        diagnostics=root / "diagnostics",
    )
    value.ensure()
    return value


def test_main_window_exposes_v2_routes_and_article_columns(qtbot, tmp_path, monkeypatch) -> None:
    app_paths = paths(tmp_path)
    protector = PlaintextProtector()
    storage = Storage(app_paths.database, protector)
    storage.upsert_monitored_planet("planet-1", "测试星球", "owner-1", "星主")
    target = storage.save_wechat_target("唯一好友", TargetType.PERSON)
    first = storage.add_forward_route("planet-1", target.target_id, enabled=True)
    duplicate = storage.add_forward_route("planet-1", target.target_id, enabled=True)
    storage.set_setting("planet_id", "planet-1")
    storage.set_setting("planet_name", "测试星球")
    storage.set_setting("owner_id", "owner-1")
    storage.set_setting("owner_name", "星主")
    storage.set_setting("skill_user_id", "user-1")
    storage.set_setting("web_user_id", "user-1")
    monkeypatch.setattr(MainWindow, "_sync_default_group_config", lambda *_args, **_kwargs: None)
    context = SimpleNamespace(
        paths=app_paths,
        storage=storage,
        vault=EncryptedFileVault(app_paths.records, app_paths.temporary, protector),
        zsxq=SimpleNamespace(),
        wechat=SimpleNamespace(),
    )
    controller = StubController()
    window = MainWindow(context, controller)
    qtbot.addWidget(window)
    qtbot.addWidget(controller.overlay)

    assert window.tabs.tabText(2) == "转发规则"
    assert window.route_table.accessibleName() == "转发规则表"
    assert window.route_table.rowCount() == 2
    assert window.route_table.item(0, 3).text() == "个人"
    assert window.route_table.item(0, 4).text() == "已启用"
    assert window.route_table.item(1, 4).text() == "已停用"
    assert "重复" in window.route_table.item(1, 7).text()
    assert window.route_table.item(1, 7).foreground().color().name() == "#c24141"
    assert [
        window.article_table.horizontalHeaderItem(index).text() for index in range(6)
    ] == ["知识星球", "星主", "发布时间", "预计发送时间", "目标数", "标题 / 状态"]
    assert first.enabled is True
    assert duplicate.duplicate_of_route_id == first.route_id
    assert not hasattr(window, "export_routes_button")
    assert "预览最新文章" not in window.readiness_label.text()

    window._planet_list_succeeded(
        [
            ZsxqGroup("planet-1", "测试星球", "owner-1", "星主一"),
            ZsxqGroup("planet-2", "第二星球", "owner-2", "星主二"),
        ]
    )

    assert window.route_planet_combo.count() == 2
    assert [
        window.route_planet_combo.itemText(index)
        for index in range(window.route_planet_combo.count())
    ] == ["星主一 · 测试星球", "星主二 · 第二星球"]
    assert window.import_groups_button.isEnabled()

    storage.set_setting("onboarding_version", 2)
    storage.set_setting("test_send_completed_at", "2026-07-30T15:30:00+08:00")
    assert window._basic_configuration_ready(storage.list_forward_routes()) is True

    storage.upsert_monitored_planet("planet-2", "第二星球", "owner-2", "星主二")
    storage.upsert_monitored_planet("planet-3", "第三星球", "owner-3", "星主三")
    window.refresh_all()

    assert window.planet_summary.text() == "1 个"
    assert window.planet_summary.toolTip() == "测试星球"
    assert window.owner_summary.text() == "星主"
    assert window.owner_summary.toolTip() == "星主"
