from __future__ import annotations

from pathlib import Path

import pytest

from xingqiu_forwarder.scheduler import WindowsTaskScheduler


def test_scheduler_builds_one_shot_worker_definitions() -> None:
    scheduler = WindowsTaskScheduler(Path(r"C:\Program Files\星球转发助手\app.exe"))

    definitions = scheduler.definitions(skill_minutes=2, browser_hours=1)

    assert [item.schedule for item in definitions] == ["MINUTE", "HOURLY"]
    assert [item.interval for item in definitions] == [2, 1]
    assert all("worker" in item.command for item in definitions)
    assert all("app.exe\"" in item.command for item in definitions)


@pytest.mark.parametrize("skill,browser", [(1, 1), (61, 1), (2, 0), (2, 25)])
def test_scheduler_rejects_out_of_range_intervals(skill: int, browser: int) -> None:
    scheduler = WindowsTaskScheduler(Path(r"C:\app.exe"))

    with pytest.raises(ValueError):
        scheduler.definitions(skill_minutes=skill, browser_hours=browser)


def test_scheduler_prefix_can_be_isolated_for_lifecycle_tests(monkeypatch) -> None:
    monkeypatch.setenv("XINGQIU_FORWARDER_TASK_PREFIX", "XingqiuForwarderLifecycleTest")
    scheduler = WindowsTaskScheduler(Path(r"C:\app.exe"))

    definitions = scheduler.definitions(skill_minutes=2, browser_hours=1)

    assert [item.name for item in definitions] == [
        r"XingqiuForwarderLifecycleTest\SkillCheck",
        r"XingqiuForwarderLifecycleTest\BrowserFallback",
    ]
