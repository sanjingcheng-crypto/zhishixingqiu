from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

from .browser import BrowserExtractionError, ExtractedPost, KnowledgePlanetBrowser, TOPIC_URL
from .models import MonitoredPlanet, PostPayload
from .paths import AppPaths
from .pipeline import PipelineResult, PreparedFile
from .renderer import PostRenderer, RenderLimitError
from .security import EncryptedFileVault
from .storage import Storage


WAIT_AFTER_PUBLISH = timedelta(minutes=10)
COMMENT_RETRY_INTERVAL = timedelta(minutes=5)
COMMENT_RETRY_WINDOW = timedelta(hours=2)
MAX_AUTO_IMAGES = 30
MAX_AUTO_BYTES = 100 * 1024 * 1024


@dataclass(frozen=True)
class ScanResult:
    discovered: int = 0
    queued: int = 0
    needs_attention: int = 0


class MultiPlanetPipeline:
    """2.0 discovery queue: discover first, fetch the final snapshot only when due."""

    def __init__(
        self,
        storage: Storage,
        paths: AppPaths,
        browser: KnowledgePlanetBrowser,
        renderer: PostRenderer,
        vault: EncryptedFileVault,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.storage = storage
        self.paths = paths
        self.browser = browser
        self.renderer = renderer
        self.vault = vault
        self.now = now or (lambda: datetime.now(timezone.utc))

    def run(self) -> PipelineResult:
        current = self._aware(self.now())
        discovered = self._discover(current)
        queued, attention = self._process_due(current)
        if discovered or queued or attention:
            status = "processed"
        elif self.storage.due_topic_candidates(current.isoformat(timespec="seconds")):
            status = "retrying"
        else:
            status = "unchanged"
        return PipelineResult(status, discovered, queued, attention)

    def _discover(self, current: datetime) -> int:
        discovered = 0
        for planet in self.storage.list_monitored_planets():
            if not planet.enabled:
                continue
            routes = self.storage.enabled_routes_for_planet(planet.planet_id)
            if not routes:
                continue
            posts = self._fetch_planet(planet)
            observed = [post.payload.topic_id for post in posts]
            if not planet.baseline_topic_ids:
                self.storage.set_planet_baseline(planet.planet_id, observed, enabled=True)
                continue
            baseline = set(planet.baseline_topic_ids)
            for post in reversed(posts):
                topic_id = post.payload.topic_id
                if topic_id in baseline or self.storage.has_topic(topic_id):
                    continue
                published = self._parse(post.payload.published_at) or current
                route_ids = [
                    route.route_id
                    for route in routes
                    if self._parse(route.effective_from) is None
                    or self._parse(route.effective_from) <= published
                ]
                if not route_ids:
                    continue
                self.storage.add_topic_candidate(
                    planet_id=planet.planet_id,
                    owner_id=planet.owner_id,
                    topic_id=topic_id,
                    published_at=published.isoformat(timespec="seconds"),
                    eligible_at=(published + WAIT_AFTER_PUBLISH).isoformat(timespec="seconds"),
                    route_ids=route_ids,
                    discovered_at=current.isoformat(timespec="seconds"),
                )
                discovered += 1
            self.storage.set_planet_baseline(planet.planet_id, observed, enabled=True)
        return discovered

    def _process_due(self, current: datetime) -> tuple[int, int]:
        queued = 0
        attention = 0
        posts_by_planet: dict[str, list[ExtractedPost]] = {}
        planets = {item.planet_id: item for item in self.storage.list_monitored_planets()}
        for candidate in self.storage.due_topic_candidates(
            current.isoformat(timespec="seconds")
        ):
            candidate_id = int(candidate["id"])
            planet = planets.get(str(candidate["planet_id"]))
            if planet is None or not planet.enabled:
                self.storage.mark_topic_candidate(
                    candidate_id,
                    "cancelled",
                    error="知识星球监控已停用",
                )
                continue
            route_ids = tuple(str(item) for item in candidate["route_snapshot"])
            current_route_ids = {
                route.route_id
                for route in self.storage.enabled_routes_for_planet(planet.planet_id)
            }
            route_ids = tuple(item for item in route_ids if item in current_route_ids)
            if not route_ids:
                self.storage.mark_topic_candidate(
                    candidate_id,
                    "cancelled",
                    error="文章等待期间相关转发规则已停用或删除",
                )
                continue
            try:
                if planet.planet_id not in posts_by_planet:
                    posts_by_planet[planet.planet_id] = self._fetch_planet(planet)
                post = next(
                    (
                        item
                        for item in posts_by_planet[planet.planet_id]
                        if item.payload.topic_id == str(candidate["topic_id"])
                    ),
                    None,
                )
                if post is None:
                    raise BrowserExtractionError(
                        "文章已删除、不可见，或已不在可验证的主题范围内"
                    )
                snapshot = self.browser.fetch_post_snapshot(post)
                post_id = self._prepare_and_enqueue(
                    snapshot,
                    route_ids=route_ids,
                    eligible_at=str(candidate["eligible_at"]),
                )
                self.storage.mark_topic_candidate(candidate_id, "queued")
                if self.storage.get_post_state(post_id).value == "needs_attention":
                    attention += 1
                else:
                    queued += 1
            except Exception as error:
                if self._retry_candidate(candidate, current, str(error)):
                    continue
                attention += 1
        return queued, attention

    def _prepare_and_enqueue(
        self,
        post: ExtractedPost,
        *,
        route_ids: Sequence[str],
        eligible_at: str,
    ) -> int:
        if post.unsupported_attachments:
            labels = "、".join(post.unsupported_attachments)
            return self.storage.enqueue_attention_post(
                post.payload,
                f"原贴包含暂不支持的附件：{labels}",
            )
        snapshot = self.storage.save_content_snapshot(post.payload)
        image_root = self.paths.temporary / "v2-source-images" / post.payload.topic_id
        pdf_root = self.paths.temporary / "v2-source-pdfs" / post.payload.topic_id
        try:
            image_map = self.browser.download_posts_images([post], image_root)
            pages = self.renderer.render(
                post.payload,
                image_map.get(post.payload.topic_id, []),
            )
            files: tuple[PreparedFile, ...] = ()
            if post.pdf_files:
                pdf_map = self.browser.download_posts_pdfs([post], pdf_root)
                files = self._store_pdf_files(
                    post,
                    pdf_map.get(post.payload.topic_id, []),
                )
            total_bytes = sum(page.encrypted_path.stat().st_size for page in pages) + sum(
                item.size for item in files
            )
            if len(pages) > MAX_AUTO_IMAGES:
                raise RenderLimitError("正文和评论超过 30 张图片，请预览后手动确认")
            if total_bytes > MAX_AUTO_BYTES:
                raise RenderLimitError("正文、评论和 PDF 总计超过 100 MB，请预览后手动确认")
            return self.storage.enqueue_content_snapshot(
                snapshot.snapshot_id,
                [
                    (str(page.encrypted_path), page.width, page.height)
                    for page in pages
                ],
                encrypted_files=[
                    (str(item.encrypted_path), item.name, item.size) for item in files
                ],
                route_ids=route_ids,
                eligible_at=eligible_at,
            )
        except RenderLimitError as error:
            return self.storage.enqueue_attention_post(post.payload, str(error))
        finally:
            self._clear(image_root)
            self._clear(pdf_root)

    def _store_pdf_files(
        self,
        post: ExtractedPost,
        downloaded_paths: Sequence[Path],
    ) -> tuple[PreparedFile, ...]:
        if len(downloaded_paths) != len(post.pdf_files):
            raise BrowserExtractionError("PDF 下载数量与原帖附件数量不一致")
        result: list[PreparedFile] = []
        for index, (source, downloaded) in enumerate(
            zip(post.pdf_files, downloaded_paths, strict=True), start=1
        ):
            encrypted = self.vault.store(
                f"{post.payload.topic_id}/attachment-{index:02d}.pdf.dpapi",
                downloaded.read_bytes(),
            )
            result.append(PreparedFile(encrypted, source.name, downloaded.stat().st_size))
        return tuple(result)

    def _retry_candidate(
        self,
        candidate: dict,
        current: datetime,
        error: str,
    ) -> bool:
        discovered = self._parse(str(candidate["discovered_at"])) or current
        if current - discovered >= COMMENT_RETRY_WINDOW:
            self.storage.mark_topic_candidate(
                int(candidate["id"]),
                "needs_attention",
                error=error,
                increment_retry=True,
            )
            return False
        self.storage.mark_topic_candidate(
            int(candidate["id"]),
            "retry",
            error=error,
            next_retry_at=(current + COMMENT_RETRY_INTERVAL).isoformat(timespec="seconds"),
            increment_retry=True,
        )
        return True

    def _fetch_planet(self, planet: MonitoredPlanet) -> list[ExtractedPost]:
        candidates = self.browser.discover_owner_topics(
            group_id=planet.planet_id,
            group_name=planet.planet_name,
            owner_id=planet.owner_id,
            owner_name=planet.owner_name,
            limit=30,
        )
        return [
            ExtractedPost(
                PostPayload(
                    topic_id=item.topic_id,
                    planet_id=item.scope.planet_id,
                    planet_name=item.scope.planet_name,
                    owner_id=item.scope.owner_id,
                    owner_name=item.scope.owner_name,
                    published_at=item.published_at,
                    text=item.summary,
                    source_url=TOPIC_URL.format(
                        group_id=item.scope.planet_id,
                        topic_id=item.topic_id,
                    ),
                ),
                (),
                (),
            )
            for item in candidates
        ]

    def _clear(self, path: Path) -> None:
        if not path.exists():
            return
        resolved = path.resolve()
        temporary = self.paths.temporary.resolve()
        if temporary not in resolved.parents:
            raise RuntimeError("拒绝清理应用临时目录之外的路径")
        shutil.rmtree(resolved)

    @staticmethod
    def _parse(value: str) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return MultiPlanetPipeline._aware(parsed)

    @staticmethod
    def _aware(value: datetime) -> datetime:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
