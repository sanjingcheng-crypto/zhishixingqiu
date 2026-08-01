from __future__ import annotations

import locale
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


TASK_PREFIX = "XingqiuForwarder"


def task_prefix() -> str:
    return os.environ.get("XINGQIU_FORWARDER_TASK_PREFIX", TASK_PREFIX)


@dataclass(frozen=True)
class ScheduledTask:
    name: str
    command: str
    schedule: str
    interval: int


@dataclass(frozen=True)
class ScheduledTaskState:
    name: str
    xml: str | None


@dataclass(frozen=True)
class SchedulerSnapshot:
    tasks: tuple[ScheduledTaskState, ...]


class WindowsTaskScheduler:
    def __init__(self, worker_executable: Path | None = None) -> None:
        if os.name != "nt":
            raise RuntimeError("Windows 任务计划程序仅支持 Windows")
        self.worker_executable = worker_executable or Path(sys.executable).resolve()

    def definitions(self, skill_minutes: int, browser_hours: int) -> list[ScheduledTask]:
        if not 2 <= skill_minutes <= 60:
            raise ValueError("Skill 检测间隔必须为 2–60 分钟")
        if not 1 <= browser_hours <= 24:
            raise ValueError("浏览器兜底间隔必须为 1–24 小时")
        return [
            ScheduledTask(
                name=f"{task_prefix()}\\SkillCheck",
                command=self._worker_command("worker", "check-skill"),
                schedule="MINUTE",
                interval=skill_minutes,
            ),
            ScheduledTask(
                name=f"{task_prefix()}\\BrowserFallback",
                command=self._worker_command("worker", "check-browser"),
                schedule="DAILY" if browser_hours == 24 else "HOURLY",
                interval=1 if browser_hours == 24 else browser_hours,
            ),
        ]

    def install(self, skill_minutes: int, browser_hours: int) -> SchedulerSnapshot:
        previous = self.capture()
        try:
            for task in self.definitions(skill_minutes, browser_hours):
                self._run(
                    "/Create",
                    "/TN",
                    task.name,
                    "/TR",
                    task.command,
                    "/SC",
                    task.schedule,
                    "/MO",
                    str(task.interval),
                    "/RL",
                    "LIMITED",
                    "/IT",
                    "/F",
                )
        except Exception:
            self.restore(previous)
            raise
        return previous

    def capture(self) -> SchedulerSnapshot:
        prefix = task_prefix()
        names = (f"{prefix}\\SkillCheck", f"{prefix}\\BrowserFallback")
        return SchedulerSnapshot(
            tuple(ScheduledTaskState(name, self._query_xml(name)) for name in names)
        )

    def restore(self, snapshot: SchedulerSnapshot) -> None:
        errors: list[str] = []
        for task in snapshot.tasks:
            try:
                if task.xml is None:
                    self._run("/Delete", "/TN", task.name, "/F", allow_missing=True)
                else:
                    self._restore_xml(task.name, task.xml)
            except Exception as error:
                errors.append(f"{task.name}: {error}")
        if errors:
            raise RuntimeError("；".join(errors))

    def remove(self) -> None:
        prefix = task_prefix()
        for name in (f"{prefix}\\SkillCheck", f"{prefix}\\BrowserFallback"):
            self._run("/Delete", "/TN", name, "/F", allow_missing=True)

    def _worker_command(self, *arguments: str) -> str:
        quoted_executable = f'"{self.worker_executable}"'
        if getattr(sys, "frozen", False):
            return " ".join((quoted_executable, *arguments))
        return " ".join((quoted_executable, "-m", "xingqiu_forwarder", *arguments))

    @staticmethod
    def _query_xml(name: str) -> str | None:
        completed = WindowsTaskScheduler._execute("/Query", "/TN", name, "/XML")
        if completed.returncode == 0:
            return completed.stdout
        message = (completed.stderr or completed.stdout).casefold()
        if any(value in message for value in ("cannot find", "does not exist", "找不到")):
            return None
        raise RuntimeError((completed.stderr or completed.stdout).strip())

    def _restore_xml(self, name: str, xml: str) -> None:
        path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-16", suffix=".xml", delete=False
            ) as handle:
                handle.write(xml)
                path = Path(handle.name)
            self._run("/Create", "/TN", name, "/XML", str(path), "/F")
        finally:
            if path is not None:
                path.unlink(missing_ok=True)

    @staticmethod
    def _execute(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["schtasks.exe", *arguments],
            capture_output=True,
            text=True,
            encoding=locale.getpreferredencoding(False),
            errors="replace",
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    @staticmethod
    def _run(*arguments: str, allow_missing: bool = False) -> None:
        completed = WindowsTaskScheduler._execute(*arguments)
        if completed.returncode:
            message = (completed.stderr or completed.stdout).strip()
            missing = any(
                value in message.casefold()
                for value in ("cannot find", "does not exist", "找不到")
            )
            if not (allow_missing and missing):
                raise RuntimeError(message)
