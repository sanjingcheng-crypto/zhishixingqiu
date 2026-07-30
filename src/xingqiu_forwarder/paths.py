from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .version import APP_ID


@dataclass(frozen=True)
class AppPaths:
    root: Path
    database: Path
    logs: Path
    records: Path
    browser_profile: Path
    temporary: Path
    diagnostics: Path

    @classmethod
    def discover(cls) -> "AppPaths":
        override = os.environ.get("XINGQIU_FORWARDER_DATA_DIR")
        if override:
            root = Path(override).expanduser().resolve()
        else:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise RuntimeError("LOCALAPPDATA is unavailable; Windows user profile is required")
            root = Path(local_app_data) / APP_ID
        return cls(
            root=root,
            database=root / "state.db",
            logs=root / "logs",
            records=root / "records",
            browser_profile=root / "browser-profile",
            temporary=root / "temp",
            diagnostics=root / "diagnostics",
        )

    def ensure(self) -> None:
        for directory in (
            self.root,
            self.logs,
            self.records,
            self.browser_profile,
            self.temporary,
            self.diagnostics,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def installation_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)).resolve()
    return Path(__file__).resolve().parents[2]
