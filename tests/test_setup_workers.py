from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from xingqiu_forwarder.ui.setup_workers import (
    GroupImportThread,
    GroupValidationThread,
    PlanetListThread,
)


def test_planet_list_thread_returns_groups_without_blocking_ui_contract(qtbot) -> None:
    cli = Mock()
    groups = [SimpleNamespace(name="测试星球")]
    cli.list_groups.return_value = groups
    thread = PlanetListThread(cli)
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    assert results == [groups]


def test_cancelled_planet_list_thread_discards_late_result(qtbot) -> None:
    cli = Mock()
    cli.list_groups.return_value = [SimpleNamespace(name="测试星球")]
    thread = PlanetListThread(cli)
    results = []
    thread.succeeded.connect(results.append)
    thread.isInterruptionRequested = Mock(return_value=True)

    thread.run()

    assert results == []


def test_group_validation_thread_preserves_name_on_success(qtbot) -> None:
    wechat = Mock()
    thread = GroupValidationThread(wechat, "测试群")
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    wechat.validate_target.assert_called_once_with("测试群", require_group=True)
    assert results == ["测试群"]


def test_group_validation_does_not_repeat_ui_automation_after_failure(qtbot) -> None:
    wechat = Mock()
    wechat.validate_target.side_effect = RuntimeError("事件无法调用任何订户")
    thread = GroupValidationThread(wechat, "测试群")
    results = []
    failures = []
    thread.succeeded.connect(results.append)
    thread.failed.connect(failures.append)

    thread.run()

    wechat.validate_target.assert_called_once_with("测试群", require_group=True)
    assert results == []
    assert failures == ["事件无法调用任何订户"]


def test_group_import_cancel_requested_during_last_validation_discards_result(qtbot) -> None:
    wechat = Mock()
    thread = GroupImportThread(wechat, ["群一"])
    wechat.validate_target.side_effect = lambda *_args, **_kwargs: thread.request_cancel()
    results = []
    cancelled = []
    thread.succeeded.connect(results.append)
    thread.cancelled.connect(lambda: cancelled.append(True))

    thread.run()

    assert results == []
    assert cancelled == [True]
