from __future__ import annotations

import json
import platform
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

from .paths import AppPaths
from .storage import Storage
from .version import APP_NAME, BUILD_DATE, BUILD_EXPIRES_ON, VERSION


def export_diagnostics(paths: AppPaths, storage: Storage, destination: Path) -> Path:
    destination = Path(destination).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "app": APP_NAME,
        "version": VERSION,
        "build_date": BUILD_DATE,
        "expires_on": BUILD_EXPIRES_ON,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "install_id": storage.get_setting("install_id", ""),
        "system": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
        },
        "configuration": {
            "monitor_enabled": bool(storage.get_setting("monitor_enabled", False)),
            "planet_configured": bool(storage.get_setting("planet_id", "")),
            "skill_authorized": bool(storage.get_setting("skill_user_id", "")),
            "web_authorized": bool(storage.get_setting("web_user_id", "")),
            "target_group_count": len(storage.list_target_groups()),
            "monitored_planet_count": len(storage.list_monitored_planets()),
            "wechat_target_count": len(storage.list_wechat_targets()),
            "forward_route_count": len(storage.list_forward_routes()),
            "skill_interval_minutes": storage.get_setting("skill_interval", 2),
            "browser_interval_hours": storage.get_setting("browser_interval", 1),
        },
        "database": _database_summary(storage),
        "scheduled_tasks": _scheduled_task_summary(),
        "privacy": "不包含帖子正文、图片、群名、账号 ID、Cookie、密码或 Token",
    }
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=2))
        for log_path in sorted(paths.logs.glob("*.log"))[-5:]:
            archive.write(log_path, f"logs/{log_path.name}")
    return destination


def _database_summary(storage: Storage) -> dict[str, object]:
    with storage.connect() as connection:
        post_states = {
            row["state"]: row["count"]
            for row in connection.execute(
                "SELECT state, COUNT(*) AS count FROM posts GROUP BY state"
            ).fetchall()
        }
        delivery_states = {
            row["state"]: row["count"]
            for row in connection.execute(
                "SELECT state, COUNT(*) AS count FROM deliveries GROUP BY state"
            ).fetchall()
        }
    return {"post_states": post_states, "delivery_states": delivery_states}


def _scheduled_task_summary() -> dict[str, str]:
    result: dict[str, str] = {}
    for short_name in ("SkillCheck", "BrowserFallback"):
        name = f"XingqiuForwarder\\{short_name}"
        completed = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", name],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
        result[short_name] = "installed" if completed.returncode == 0 else "not_installed"
    return result
