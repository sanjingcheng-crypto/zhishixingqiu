from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from xingqiu_forwarder.scheduler import (
    ScheduledTaskState,
    SchedulerSnapshot,
    WindowsTaskScheduler,
)


def test_scheduler_builds_one_shot_worker_definitions() -> None:
    scheduler = WindowsTaskScheduler(Path(r"C:\Program Files\星球转发助手\app.exe"))

    definitions = scheduler.definitions(skill_minutes=2, browser_hours=1)

    assert [item.schedule for item in definitions] == ["MINUTE", "HOURLY"]
    assert [item.interval for item in definitions] == [2, 1]
    assert all("worker" in item.command for item in definitions)
    assert all("app.exe\"" in item.command for item in definitions)


def test_scheduler_maps_twenty_four_hour_fallback_to_daily_schedule() -> None:
    scheduler = WindowsTaskScheduler(Path(r"C:\app.exe"))

    definitions = scheduler.definitions(skill_minutes=2, browser_hours=24)

    fallback = definitions[1]
    assert fallback.schedule == "DAILY"
    assert fallback.interval == 1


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


def test_scheduler_capture_treats_missing_localized_windows_tasks_as_absent(
    monkeypatch,
) -> None:
    prefix = f"XingqiuForwarderMissingTest{uuid4().hex}"
    monkeypatch.setenv("XINGQIU_FORWARDER_TASK_PREFIX", prefix)
    scheduler = WindowsTaskScheduler(Path(r"C:\app.exe"))

    snapshot = scheduler.capture()

    assert snapshot == SchedulerSnapshot(
        (
            ScheduledTaskState(f"{prefix}\\SkillCheck", None),
            ScheduledTaskState(f"{prefix}\\BrowserFallback", None),
        )
    )


def test_scheduler_install_removes_partial_tasks_when_creation_fails() -> None:
    scheduler = WindowsTaskScheduler(Path(r"C:\app.exe"))
    previous = SchedulerSnapshot(
        (
            ScheduledTaskState(r"XingqiuForwarder\SkillCheck", "old-skill"),
            ScheduledTaskState(r"XingqiuForwarder\BrowserFallback", None),
        )
    )
    scheduler.capture = lambda: previous
    scheduler.restore = Mock()
    calls: list[tuple[str, ...]] = []

    def run(*arguments: str, allow_missing: bool = False) -> None:
        calls.append(arguments)
        if arguments[0] == "/Create" and "BrowserFallback" in arguments[2]:
            raise RuntimeError("second task failed")

    scheduler._run = run

    with pytest.raises(RuntimeError, match="second task failed"):
        scheduler.install(2, 1)

    scheduler.restore.assert_called_once_with(previous)


def test_scheduler_restore_reinstates_existing_task_and_removes_new_task() -> None:
    scheduler = WindowsTaskScheduler(Path(r"C:\app.exe"))
    scheduler._restore_xml = Mock()
    scheduler._run = Mock()
    snapshot = SchedulerSnapshot(
        (
            ScheduledTaskState(r"XingqiuForwarder\SkillCheck", "old-xml"),
            ScheduledTaskState(r"XingqiuForwarder\BrowserFallback", None),
        )
    )

    scheduler.restore(snapshot)

    scheduler._restore_xml.assert_called_once_with(
        r"XingqiuForwarder\SkillCheck", "old-xml"
    )
    scheduler._run.assert_called_once_with(
        "/Delete",
        "/TN",
        r"XingqiuForwarder\BrowserFallback",
        "/F",
        allow_missing=True,
    )
