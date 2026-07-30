from __future__ import annotations

import re
from pathlib import Path


_WINDOWS_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
}


def safe_windows_filename(value: str, fallback: str = "attachment.pdf") -> str:
    name = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")
    if not name or name in {".", ".."}:
        name = fallback
    if Path(name).stem.casefold() in _WINDOWS_RESERVED_NAMES:
        name = f"_{name}"
    if len(name) > 180:
        suffix = Path(name).suffix
        name = name[: 180 - len(suffix)].rstrip(" .") + suffix
    return name
