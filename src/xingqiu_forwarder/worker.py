from __future__ import annotations

import json
from dataclasses import dataclass

from .browser import KnowledgePlanetBrowser
from .paths import AppPaths
from .pipeline import DetectionPipeline
from .renderer import PostRenderer
from .security import EncryptedFileVault, WindowsDpapiProtector
from .storage import Storage
from .zsxq_cli import ZsxqCli
from .lifecycle import is_build_expired
from .models import utc_now_iso
from .v2_pipeline import MultiPlanetPipeline


@dataclass(frozen=True)
class WorkerResult:
    status: str
    detail: str = ""

    def as_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)


def check_skill_once() -> WorkerResult:
    paths = AppPaths.discover()
    paths.ensure()
    protector = WindowsDpapiProtector()
    storage = Storage(paths.database, protector)
    if is_build_expired():
        storage.set_setting("monitor_enabled", False)
        return WorkerResult("build_expired", "当前封闭测试版本已到期")
    if not storage.get_setting("monitor_enabled", False):
        return WorkerResult("paused", "监控尚未启动或已由用户暂停")
    if hasattr(storage, "list_monitored_planets") and storage.list_monitored_planets():
        return _check_v2_once(paths, storage, protector, "last_skill_check")
    group_id = storage.get_setting("planet_id")
    if not group_id:
        return WorkerResult("not_configured", "尚未选择知识星球")
    owner_id = storage.get_setting("owner_id")
    if not owner_id:
        return WorkerResult("not_configured", "尚未确认监控星主")
    try:
        cli = ZsxqCli()
        observed = [item.topic_id for item in KnowledgePlanetBrowser(paths, cli=cli).discover_owner_topics(
            group_id=str(group_id),
            group_name=str(storage.get_setting("planet_name", "")),
            owner_id=str(owner_id),
            owner_name=str(storage.get_setting("owner_name", "")),
        )]
        storage.set_setting(
            "owner_topic_observed_scope",
            {
                "account_id": str(storage.get_setting("skill_user_id", "")),
                "group_id": str(group_id),
                "owner_id": str(owner_id),
                "topic_ids": observed,
                "at": utc_now_iso(),
            },
        )
        baseline = storage.get_setting("owner_topic_baseline", None)
        storage.set_setting("owner_topic_observed", observed)
        if baseline is None:
            storage.set_setting("owner_topic_baseline", observed)
            known = [str(value) for value in storage.get_setting("known_topic_ids", [])]
            storage.set_setting(
                "known_topic_ids",
                (
                    known
                    + [topic_id for topic_id in observed if topic_id not in known]
                )[-500:],
            )
            storage.set_setting("known_topic_baseline_initialized", True)
            result = WorkerResult("baseline_initialized")
        elif baseline == observed:
            result = WorkerResult("unchanged")
        else:
            pipeline_result = _pipeline(paths, storage, protector).run_browser_check()
            if pipeline_result.status in {"baseline_initialized", "unchanged", "processed"}:
                storage.set_setting("owner_topic_baseline", observed)
            result = WorkerResult(
                pipeline_result.status,
                f"发现 {pipeline_result.discovered} 篇，排队 {pipeline_result.queued} 篇，需处理 {pipeline_result.needs_attention} 篇",
            )
    except Exception as error:
        _record_check(storage, "last_skill_check", "failed", str(error))
        raise
    _record_check(storage, "last_skill_check", result.status, result.detail)
    return result


def check_browser_once() -> WorkerResult:
    paths = AppPaths.discover()
    paths.ensure()
    protector = WindowsDpapiProtector()
    storage = Storage(paths.database, protector)
    if is_build_expired():
        storage.set_setting("monitor_enabled", False)
        return WorkerResult("build_expired", "当前封闭测试版本已到期")
    if not storage.get_setting("monitor_enabled", False):
        return WorkerResult("paused", "监控尚未启动或已由用户暂停")
    if hasattr(storage, "list_monitored_planets") and storage.list_monitored_planets():
        return _check_v2_once(paths, storage, protector, "last_browser_check")
    try:
        pipeline_result = _pipeline(paths, storage, protector).run_browser_check()
    except Exception as error:
        _record_check(storage, "last_browser_check", "failed", str(error))
        raise
    result = WorkerResult(
        pipeline_result.status,
        f"发现 {pipeline_result.discovered} 篇，排队 {pipeline_result.queued} 篇，需处理 {pipeline_result.needs_attention} 篇",
    )
    _record_check(storage, "last_browser_check", result.status, result.detail)
    return result


def _record_check(storage: Storage, key: str, status: str, detail: str = "") -> None:
    storage.set_setting(
        key,
        {"at": utc_now_iso(), "status": status, "detail": detail[:300]},
    )


def _pipeline(
    paths: AppPaths,
    storage: Storage,
    protector: WindowsDpapiProtector,
) -> DetectionPipeline:
    vault = EncryptedFileVault(paths.records, paths.temporary, protector)
    cli = ZsxqCli()
    return DetectionPipeline(
        storage=storage,
        paths=paths,
        browser=KnowledgePlanetBrowser(paths, cli=cli),
        renderer=PostRenderer(vault),
    )


def _check_v2_once(
    paths: AppPaths,
    storage: Storage,
    protector: WindowsDpapiProtector,
    record_key: str,
) -> WorkerResult:
    changed = False
    try:
        cli = ZsxqCli()
        browser = KnowledgePlanetBrowser(paths, cli=cli)
        for planet in storage.list_monitored_planets():
            if not planet.enabled:
                continue
            observed = [item.topic_id for item in browser.discover_owner_topics(
                group_id=planet.planet_id,
                group_name=planet.planet_name,
                owner_id=planet.owner_id,
                owner_name=planet.owner_name,
            )]
            storage.set_setting(
                f"owner_topic_observed_scope:{planet.planet_id}",
                {
                    "account_id": str(storage.get_setting("skill_user_id", "")),
                    "group_id": planet.planet_id,
                    "owner_id": planet.owner_id,
                    "topic_ids": observed,
                    "at": utc_now_iso(),
                },
            )
            if not planet.baseline_topic_ids:
                storage.set_planet_baseline(planet.planet_id, observed, enabled=True)
            elif tuple(observed) != planet.baseline_topic_ids:
                changed = True
        due = bool(storage.due_topic_candidates())
        if not changed and not due:
            result = WorkerResult("unchanged", "没有新文章，不抓取网页内容")
        else:
            vault = EncryptedFileVault(paths.records, paths.temporary, protector)
            pipeline_result = MultiPlanetPipeline(
                storage,
                paths,
                KnowledgePlanetBrowser(paths, cli=cli),
                PostRenderer(vault),
                vault,
            ).run()
            result = WorkerResult(
                pipeline_result.status,
                f"发现 {pipeline_result.discovered} 篇，排队 {pipeline_result.queued} 篇，需处理 {pipeline_result.needs_attention} 篇",
            )
    except Exception as error:
        _record_check(storage, record_key, "failed", str(error))
        raise
    _record_check(storage, record_key, result.status, result.detail)
    return result
