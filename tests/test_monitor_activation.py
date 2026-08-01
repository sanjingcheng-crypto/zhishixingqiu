from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from xingqiu_forwarder.monitor_activation import (
    MonitorActivationError,
    MonitorActivationService,
)
from xingqiu_forwarder.models import TargetType
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.topic_reader import TopicCandidate, TopicScope


def _route(**overrides):
    values = {
        "planet_id": "planet-1",
        "enabled": True,
        "validation_status": "valid",
        "confirmation_status": "confirmed",
        "duplicate_of_route_id": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _planet(*, baseline=(), enabled=False):
    return SimpleNamespace(
        planet_id="planet-1",
        planet_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        enabled=enabled,
        baseline_topic_ids=tuple(baseline),
    )


class _Storage:
    def __init__(self) -> None:
        self.settings = {
            "skill_user_id": "user-1",
            "web_user_id": "user-1",
            "skill_interval": 2,
            "browser_interval": 1,
            "monitor_enabled": False,
        }
        self.routes = [_route()]
        self.planets = [_planet()]
        self.commits: list[dict[str, tuple[str, ...]]] = []

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def list_forward_routes(self):
        return self.routes

    def list_monitored_planets(self):
        return self.planets

    def commit_monitor_activation(self, baselines):
        self.commits.append(dict(baselines))
        self.settings["monitor_enabled"] = True


def _candidate(topic_id: str) -> TopicCandidate:
    return TopicCandidate(
        topic_id,
        TopicScope("planet-1", "测试星球", "owner-1", "星主"),
        "2026-08-01T10:00:00+08:00",
        "摘要",
    )


def test_activate_commits_baseline_only_after_scheduler_install_succeeds() -> None:
    storage = _Storage()
    source = Mock()
    source.discover_owner_topics.return_value = (_candidate("topic-2"), _candidate("topic-1"))
    scheduler = Mock()
    events: list[str] = []
    scheduler.install.side_effect = lambda *_: events.append("schedule")
    original_commit = storage.commit_monitor_activation
    storage.commit_monitor_activation = Mock(
        side_effect=lambda values: (events.append("commit"), original_commit(values))
    )

    result = MonitorActivationService(storage, source, scheduler).activate()

    assert events == ["schedule", "commit"]
    assert storage.commits == [{"planet-1": ("topic-2", "topic-1")}]
    assert storage.settings["monitor_enabled"] is True
    assert result.initialized_planet_ids == ("planet-1",)
    scheduler.install.assert_called_once_with(2, 1)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda value: value.settings.update(web_user_id=""), "账号尚未授权"),
        (lambda value: value.settings.update(web_user_id="other"), "账号不一致"),
        (lambda value: setattr(value, "routes", []), "已确认路线"),
        (
            lambda value: setattr(
                value, "routes", [_route(confirmation_status="pending")]
            ),
            "已确认路线",
        ),
    ],
)
def test_precondition_failure_does_not_install_or_commit(mutate, message) -> None:
    storage = _Storage()
    mutate(storage)
    source = Mock()
    scheduler = Mock()

    with pytest.raises(MonitorActivationError, match=message):
        MonitorActivationService(storage, source, scheduler).activate()

    scheduler.install.assert_not_called()
    assert storage.commits == []
    assert storage.settings["monitor_enabled"] is False


def test_baseline_failure_does_not_install_or_commit() -> None:
    storage = _Storage()
    source = Mock()
    source.discover_owner_topics.side_effect = RuntimeError("网络不可用")
    scheduler = Mock()

    with pytest.raises(MonitorActivationError, match="无法建立监控基线"):
        MonitorActivationService(storage, source, scheduler).activate()

    scheduler.install.assert_not_called()
    assert storage.commits == []


def test_scheduler_failure_leaves_persistent_state_unchanged() -> None:
    storage = _Storage()
    source = Mock()
    source.discover_owner_topics.return_value = (_candidate("topic-1"),)
    scheduler = Mock()
    scheduler.install.side_effect = RuntimeError("创建任务失败")

    with pytest.raises(MonitorActivationError, match="后台计划安装失败"):
        MonitorActivationService(storage, source, scheduler).activate()

    assert storage.commits == []
    assert storage.settings["monitor_enabled"] is False


def test_commit_failure_removes_installed_scheduler() -> None:
    storage = _Storage()
    storage.commit_monitor_activation = Mock(side_effect=RuntimeError("数据库失败"))
    source = Mock()
    source.discover_owner_topics.return_value = (_candidate("topic-1"),)
    scheduler = Mock()

    with pytest.raises(MonitorActivationError, match="持久化监控状态失败"):
        MonitorActivationService(storage, source, scheduler).activate()

    scheduler.remove.assert_called_once_with()
    assert storage.settings["monitor_enabled"] is False


def test_storage_commits_all_activation_state_in_one_transaction(tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    storage.upsert_monitored_planet(
        "planet-1", "测试星球", "owner-1", "星主", enabled=False
    )

    storage.commit_monitor_activation({"planet-1": ("topic-2", "topic-1")})

    planet = storage.list_monitored_planets()[0]
    assert planet.enabled is True
    assert planet.baseline_topic_ids == ("topic-2", "topic-1")
    assert storage.get_setting("monitor_enabled") is True
    assert storage.get_setting("onboarding_completed") is True


def test_storage_activation_rolls_back_everything_when_one_planet_is_missing(
    tmp_path,
) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    storage.upsert_monitored_planet(
        "planet-1", "测试星球", "owner-1", "星主", enabled=False
    )

    with pytest.raises(ValueError, match="监控星球不存在"):
        storage.commit_monitor_activation(
            {"planet-1": ("topic-1",), "missing": ("topic-x",)}
        )

    planet = storage.list_monitored_planets()[0]
    assert planet.enabled is False
    assert planet.baseline_topic_ids == ()
    assert storage.get_setting("monitor_enabled", False) is False


def test_service_success_keeps_real_domain_state_consistent(tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    storage.set_setting("skill_user_id", "user-1")
    storage.set_setting("web_user_id", "user-1")
    storage.upsert_monitored_planet(
        "planet-1", "测试星球", "owner-1", "星主", enabled=False
    )
    target = storage.save_wechat_target("项目群", TargetType.GROUP)
    storage.add_forward_route("planet-1", target.target_id, enabled=True)
    storage.confirm_enabled_routes()
    source = Mock()
    source.discover_owner_topics.return_value = (_candidate("topic-1"),)
    scheduler = Mock()

    MonitorActivationService(storage, source, scheduler).activate()

    planet = storage.list_monitored_planets()[0]
    assert storage.get_setting("monitor_enabled") is True
    assert planet.enabled is True
    assert planet.baseline_topic_ids == ("topic-1",)
    scheduler.install.assert_called_once_with(2, 1)
