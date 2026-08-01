from __future__ import annotations

import os
import subprocess
import sys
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
                schedule="HOURLY",
                interval=browser_hours,
            ),
        ]

    def install(self, skill_minutes: int, browser_hours: int) -> None:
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
            self.remove()
            raise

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
    def _run(*arguments: str, allow_missing: bool = False) -> None:
        completed = subprocess.run(
            ["schtasks.exe", *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if completed.returncode and not allow_missing:
            raise RuntimeError((completed.stderr or completed.stdout).strip())
