from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .paths import AppPaths
from .storage import Storage


DEFAULT_RETENTION_DAYS = 30
DEFAULT_SIZE_LIMIT = 2 * 1024 * 1024 * 1024


@dataclass(frozen=True)
class CleanupPlan:
    post_ids: tuple[int, ...]
    paths: tuple[Path, ...]
    bytes_to_reclaim: int
    total_record_bytes: int

    @property
    def needed(self) -> bool:
        return bool(self.post_ids)


def plan_cleanup(
    storage: Storage,
    paths: AppPaths,
    now: datetime | None = None,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    size_limit: int = DEFAULT_SIZE_LIMIT,
) -> CleanupPlan:
    current = now or datetime.now(timezone.utc)
    cutoff = current - timedelta(days=retention_days)
    candidates = storage.completed_posts_for_cleanup()
    selected: list[dict] = []
    selected_ids: set[int] = set()
    total_size = sum(file.stat().st_size for file in paths.records.rglob("*") if file.is_file())
    reclaimed = 0

    for item in candidates:
        completed = _parse_time(item["completed_at"])
        if completed is not None and completed < cutoff:
            selected.append(item)
            selected_ids.add(item["post_id"])
            reclaimed += _paths_size(item["paths"])

    excess_after_age_cleanup = max(0, total_size - reclaimed - size_limit)
    if excess_after_age_cleanup:
        for item in candidates:
            if item["post_id"] in selected_ids:
                continue
            selected.append(item)
            selected_ids.add(item["post_id"])
            size = _paths_size(item["paths"])
            reclaimed += size
            excess_after_age_cleanup -= size
            if excess_after_age_cleanup <= 0:
                break

    return CleanupPlan(
        tuple(item["post_id"] for item in selected),
        tuple(path for item in selected for path in item["paths"]),
        reclaimed,
        total_size,
    )


def apply_cleanup(storage: Storage, paths: AppPaths, plan: CleanupPlan) -> int:
    removed = storage.delete_completed_posts(plan.post_ids)
    record_root = paths.records.resolve()
    for raw_path in plan.paths:
        candidate = raw_path.resolve()
        if record_root not in candidate.parents:
            continue
        candidate.unlink(missing_ok=True)
        parent = candidate.parent
        if parent != record_root and parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
    return removed


def _parse_time(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _paths_size(values: list[Path]) -> int:
    return sum(path.stat().st_size for path in values if path.is_file())
