from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .models import ForwardRoute, MonitoredPlanet, ValidationStatus
from .scheduler import SchedulerSnapshot
from .topic_reader import TopicCandidate


class MonitorActivationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class MonitorActivationResult:
    initialized_planet_ids: tuple[str, ...]


class MonitorStorage(Protocol):
    def get_setting(self, key: str, default: Any = None) -> Any: ...

    def list_forward_routes(self) -> list[ForwardRoute]: ...

    def list_monitored_planets(self) -> list[MonitoredPlanet]: ...

    def commit_monitor_activation(
        self, baselines: dict[str, tuple[str, ...]]
    ) -> None: ...

    def commit_monitor_intervals(
        self, skill_minutes: int, browser_hours: int
    ) -> None: ...


class TopicSource(Protocol):
    def discover_owner_topics(
        self,
        *,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int,
    ) -> tuple[TopicCandidate, ...]: ...


class TaskScheduler(Protocol):
    def install(
        self, skill_minutes: int, browser_hours: int
    ) -> SchedulerSnapshot: ...

    def restore(self, snapshot: SchedulerSnapshot) -> None: ...


class MonitorActivationService:
    """Atomically establish every invariant required for background monitoring."""

    def __init__(
        self,
        storage: MonitorStorage,
        topic_source: TopicSource,
        scheduler: TaskScheduler,
    ) -> None:
        self.storage = storage
        self.topic_source = topic_source
        self.scheduler = scheduler

    def activate(self) -> MonitorActivationResult:
        self._validate_authorization()
        routes = self.storage.list_forward_routes()
        if any(route.duplicate_of_route_id for route in routes):
            raise MonitorActivationError(
                "duplicate_routes", "存在重复路线，无法启用监控"
            )
        enabled_routes = [
            route
            for route in routes
            if route.enabled
            and route.validation_status == ValidationStatus.VALID
            and route.confirmation_status == "confirmed"
        ]
        if not enabled_routes:
            raise MonitorActivationError(
                "missing_routes", "至少需要一条已确认路线"
            )

        planets = {
            planet.planet_id: planet
            for planet in self.storage.list_monitored_planets()
        }
        baselines: dict[str, tuple[str, ...]] = {}
        initialized: list[str] = []
        for planet_id in dict.fromkeys(route.planet_id for route in enabled_routes):
            planet = planets.get(planet_id)
            if planet is None:
                raise MonitorActivationError(
                    "missing_planet", f"路线对应的监控星球不存在：{planet_id}"
                )
            baseline = tuple(planet.baseline_topic_ids)
            if not baseline:
                try:
                    candidates = self.topic_source.discover_owner_topics(
                        group_id=planet.planet_id,
                        group_name=planet.planet_name,
                        owner_id=planet.owner_id,
                        owner_name=planet.owner_name,
                        limit=30,
                    )
                except Exception as error:
                    raise MonitorActivationError(
                        "baseline_failed",
                        f"无法建立监控基线：{planet.planet_name}\n{error}",
                    ) from error
                baseline = tuple(
                    dict.fromkeys(
                        candidate.topic_id
                        for candidate in candidates
                        if candidate.topic_id
                    )
                )
                initialized.append(planet_id)
            baselines[planet_id] = baseline

        skill_interval = int(self.storage.get_setting("skill_interval", 2) or 2)
        browser_interval = int(
            self.storage.get_setting("browser_interval", 1) or 1
        )
        try:
            previous_schedule = self.scheduler.install(
                skill_interval, browser_interval
            )
        except Exception as error:
            raise MonitorActivationError(
                "scheduler_failed", f"后台计划安装失败：{error}"
            ) from error

        try:
            self.storage.commit_monitor_activation(baselines)
        except Exception as error:
            rollback_error: Exception | None = None
            try:
                self.scheduler.restore(previous_schedule)
            except Exception as remove_error:
                rollback_error = remove_error
            detail = f"持久化监控状态失败：{error}"
            if rollback_error is not None:
                detail += f"；后台计划回滚失败：{rollback_error}"
            raise MonitorActivationError("commit_failed", detail) from error

        return MonitorActivationResult(tuple(initialized))

    def _validate_authorization(self) -> None:
        skill_user_id = str(self.storage.get_setting("skill_user_id", ""))
        web_user_id = str(self.storage.get_setting("web_user_id", ""))
        if not skill_user_id or not web_user_id:
            raise MonitorActivationError("unauthorized", "账号尚未授权")
        if skill_user_id != web_user_id:
            raise MonitorActivationError("account_mismatch", "授权账号不一致")


class MonitorIntervalService:
    """Keep persisted intervals and installed schedules in lockstep."""

    def __init__(self, storage: MonitorStorage, scheduler: TaskScheduler) -> None:
        self.storage = storage
        self.scheduler = scheduler

    def update(self, skill_minutes: int, browser_hours: int) -> None:
        previous_schedule: SchedulerSnapshot | None = None
        if bool(self.storage.get_setting("monitor_enabled", False)):
            try:
                previous_schedule = self.scheduler.install(
                    skill_minutes, browser_hours
                )
            except Exception as error:
                raise MonitorActivationError(
                    "scheduler_failed", f"后台计划更新失败：{error}"
                ) from error
        try:
            self.storage.commit_monitor_intervals(skill_minutes, browser_hours)
        except Exception as error:
            if previous_schedule is not None:
                try:
                    self.scheduler.restore(previous_schedule)
                except Exception as restore_error:
                    raise MonitorActivationError(
                        "rollback_failed",
                        f"检测频率保存失败：{error}；后台计划回滚失败：{restore_error}",
                    ) from error
            raise MonitorActivationError(
                "commit_failed", f"检测频率保存失败：{error}"
            ) from error
