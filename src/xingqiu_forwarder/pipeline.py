from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol, Sequence

from .browser import ExtractedPost, TOPIC_URL
from .models import PostPayload
from .paths import AppPaths
from .renderer import PostRenderer, RenderLimitError, RenderedPage
from .security import EncryptedFileVault
from .storage import Storage
from .topic_reader import TopicCandidate, TopicScope


@dataclass(frozen=True)
class PipelineResult:
    status: str
    discovered: int = 0
    queued: int = 0
    needs_attention: int = 0
    detail: str = ""


@dataclass(frozen=True)
class ManualPostPreparation:
    payload: PostPayload
    queue_topic_id: str
    pages: tuple[RenderedPage, ...]
    files: tuple["PreparedFile", ...] = ()


@dataclass(frozen=True)
class PreparedFile:
    encrypted_path: Path
    name: str
    size: int


class BrowserGateway(Protocol):
    def discover_owner_topics(
        self,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int = 30,
    ) -> tuple[TopicCandidate, ...]: ...

    def read_topic_snapshot(self, candidate: TopicCandidate) -> ExtractedPost: ...

    def download_posts_images(
        self,
        posts: Sequence[ExtractedPost],
        destination_root: Path,
    ) -> dict[str, list[Path]]: ...

    def download_posts_pdfs(
        self,
        posts: Sequence[ExtractedPost],
        destination_root: Path,
    ) -> dict[str, list[Path]]: ...


class RendererGateway(Protocol):
    def render(self, payload: PostPayload, image_paths: Sequence[Path]) -> list[RenderedPage]: ...


class DetectionPipeline:
    def __init__(
        self,
        storage: Storage,
        paths: AppPaths,
        browser: BrowserGateway,
        renderer: RendererGateway,
        vault: EncryptedFileVault | None = None,
    ) -> None:
        self.storage = storage
        self.paths = paths
        self.browser = browser
        self.renderer = renderer
        self.vault = vault or getattr(renderer, "vault", None)

    def run_browser_check(self, now: datetime | None = None) -> PipelineResult:
        group_id = str(self.storage.get_setting("planet_id") or "")
        group_name = str(self.storage.get_setting("planet_name") or "")
        owner_id = str(self.storage.get_setting("owner_id") or "")
        owner_name = str(self.storage.get_setting("owner_name") or "")
        if not all((group_id, group_name, owner_id, owner_name)):
            return PipelineResult("not_configured", detail="知识星球和星主尚未配置")

        posts = self._discover_posts(
            group_id=group_id,
            group_name=group_name,
            owner_id=owner_id,
            owner_name=owner_name,
            limit=30,
        )
        known = [str(value) for value in self.storage.get_setting("known_topic_ids", [])]
        baseline_initialized = bool(
            self.storage.get_setting("known_topic_baseline_initialized", False)
        )
        if not known and not baseline_initialized:
            self.storage.set_setting(
                "known_topic_ids", [post.payload.topic_id for post in posts][-500:]
            )
            self.storage.set_setting("known_topic_baseline_initialized", True)
            self.storage.set_setting("last_browser_check", {"status": "baseline_initialized"})
            return PipelineResult("baseline_initialized")

        new_posts = [
            post
            for post in reversed(posts)
            if post.payload.topic_id not in known and not self.storage.has_topic(post.payload.topic_id)
        ]
        if not new_posts:
            self.storage.set_setting("last_browser_check", {"status": "unchanged"})
            return PipelineResult("unchanged")

        current_time = now or datetime.now(timezone.utc)
        eligible: list[ExtractedPost] = []
        too_old = 0
        for post in new_posts:
            published = self._parse_published_at(post.payload.published_at)
            if published is not None and current_time.astimezone(published.tzinfo) - published > timedelta(days=7):
                too_old += 1
                continue
            eligible.append(post)
        if len(eligible) > 20:
            self.storage.set_setting(
                "pipeline_attention",
                {"reason": "待补查新帖超过 20 篇", "count": len(eligible)},
            )
            return PipelineResult(
                "overflow",
                discovered=len(new_posts),
                needs_attention=len(eligible),
                detail="待补查新帖超过 20 篇，已暂停自动发送",
            )

        eligible = [self.browser.read_topic_snapshot(self._candidate(post)) for post in eligible]
        downloadable = [
            post
            for post in eligible
            if not post.unsupported_attachments and not post.pdf_files
        ]
        pdf_posts = [
            post
            for post in eligible
            if not post.unsupported_attachments and post.pdf_files
        ]
        image_root = self.paths.temporary / "source-images"
        pdf_root = self.paths.temporary / "source-pdfs"
        image_map = self.browser.download_posts_images(downloadable, image_root)
        pdf_map = (
            self.browser.download_posts_pdfs(pdf_posts, pdf_root)
            if pdf_posts
            else {}
        )
        queued = 0
        attention = too_old
        processed_ids: list[str] = []
        try:
            for post in eligible:
                try:
                    if post.unsupported_attachments:
                        labels = "、".join(post.unsupported_attachments)
                        self.storage.enqueue_attention_post(
                            post.payload,
                            f"原贴包含暂不支持的附件：{labels}",
                        )
                        attention += 1
                    elif post.pdf_files:
                        prepared_files = self._store_pdf_files(
                            post,
                            pdf_map.get(post.payload.topic_id, []),
                            post.payload.topic_id,
                        )
                        self.storage.enqueue_post(
                            post.payload,
                            [],
                            encrypted_files=[
                                (
                                    str(item.encrypted_path),
                                    item.name,
                                    item.size,
                                )
                                for item in prepared_files
                            ],
                        )
                        queued += 1
                    else:
                        pages = self.renderer.render(
                            post.payload,
                            image_map.get(post.payload.topic_id, []),
                        )
                        self.storage.enqueue_post(
                            post.payload,
                            [
                                (str(page.encrypted_path), page.width, page.height)
                                for page in pages
                            ],
                        )
                        queued += 1
                    processed_ids.append(post.payload.topic_id)
                except RenderLimitError as error:
                    self.storage.enqueue_attention_post(post.payload, str(error))
                    processed_ids.append(post.payload.topic_id)
                    attention += 1
        finally:
            self._clear_source_images(image_root)
            self._clear_source_images(pdf_root)

        merged_known = (known + processed_ids)[-500:]
        self.storage.set_setting("known_topic_ids", merged_known)
        self.storage.set_setting(
            "last_browser_check",
            {
                "status": "processed",
                "discovered": len(new_posts),
                "queued": queued,
                "needs_attention": attention,
            },
        )
        return PipelineResult(
            "processed",
            discovered=len(new_posts),
            queued=queued,
            needs_attention=attention,
        )

    def prepare_latest_manual_send(self) -> ManualPostPreparation:
        return self.prepare_manual_send()

    def prepare_manual_send(
        self,
        topic_id: str | None = None,
        selected_post: ExtractedPost | None = None,
    ) -> ManualPostPreparation:
        group_id = str(self.storage.get_setting("planet_id") or "")
        group_name = str(self.storage.get_setting("planet_name") or "")
        owner_id = str(self.storage.get_setting("owner_id") or "")
        owner_name = str(self.storage.get_setting("owner_name") or "")
        if not all((group_id, group_name, owner_id, owner_name)):
            raise ValueError("知识星球和星主尚未配置")

        if selected_post is not None:
            if topic_id and selected_post.payload.topic_id != topic_id:
                raise ValueError("所选文章与缓存内容不一致，请刷新文章列表")
            selected = selected_post
        else:
            posts = self._discover_posts(
                group_id=group_id,
                group_name=group_name,
                owner_id=owner_id,
                owner_name=owner_name,
                limit=30,
            )
            if not posts:
                raise ValueError("当前主题流前 30 条中没有找到该星主的原帖")
            if topic_id:
                selected = next(
                    (post for post in posts if post.payload.topic_id == topic_id),
                    None,
                )
                if selected is None:
                    raise ValueError("所选文章已不在当前主题流前 30 条中，请刷新文章列表")
            else:
                selected = max(posts, key=self._latest_sort_key)
        if selected.unsupported_attachments:
            labels = "、".join(selected.unsupported_attachments)
            raise ValueError(f"所选原帖包含暂不支持的附件：{labels}")

        selected = self.browser.read_topic_snapshot(self._candidate(selected))

        queue_topic_id = f"{selected.payload.topic_id}#manual#{uuid.uuid4().hex}"
        if selected.pdf_files and not selected.image_urls:
            pdf_root = self.paths.temporary / "manual-source-pdfs"
            try:
                pdf_map = self.browser.download_posts_pdfs([selected], pdf_root)
                files = self._store_pdf_files(
                    selected,
                    pdf_map.get(selected.payload.topic_id, []),
                    queue_topic_id,
                )
            finally:
                self._clear_source_images(pdf_root)
            return ManualPostPreparation(selected.payload, queue_topic_id, (), files)
        render_payload = replace(selected.payload, topic_id=queue_topic_id)
        image_root = self.paths.temporary / "manual-source-images"
        pdf_root = self.paths.temporary / "manual-source-pdfs"
        try:
            image_map = self.browser.download_posts_images([selected], image_root)
            pages = tuple(
                self.renderer.render(
                    render_payload,
                    image_map.get(selected.payload.topic_id, []),
                )
            )
            files: tuple[PreparedFile, ...] = ()
            if selected.pdf_files:
                pdf_map = self.browser.download_posts_pdfs([selected], pdf_root)
                files = self._store_pdf_files(
                    selected,
                    pdf_map.get(selected.payload.topic_id, []),
                    queue_topic_id,
                )
        finally:
            self._clear_source_images(image_root)
            self._clear_source_images(pdf_root)
        return ManualPostPreparation(selected.payload, queue_topic_id, pages, files)

    def _discover_posts(
        self,
        *,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int,
    ) -> list[ExtractedPost]:
        candidates = self.browser.discover_owner_topics(
            group_id=group_id,
            group_name=group_name,
            owner_id=owner_id,
            owner_name=owner_name,
            limit=limit,
        )
        return [
            ExtractedPost(
                PostPayload(
                    item.topic_id,
                    item.scope.planet_id,
                    item.scope.planet_name,
                    item.scope.owner_id,
                    item.scope.owner_name,
                    item.published_at,
                    item.summary,
                    source_url=TOPIC_URL.format(
                        group_id=item.scope.planet_id, topic_id=item.topic_id
                    ),
                ),
                (),
                (),
            )
            for item in candidates
        ]

    @staticmethod
    def _candidate(post: ExtractedPost) -> TopicCandidate:
        payload = post.payload
        return TopicCandidate(
            payload.topic_id,
            TopicScope(
                payload.planet_id,
                payload.planet_name,
                payload.owner_id,
                payload.owner_name,
            ),
            payload.published_at,
            payload.text,
        )

    def _store_pdf_files(
        self,
        post: ExtractedPost,
        downloaded_paths: Sequence[Path],
        storage_topic_id: str,
    ) -> tuple[PreparedFile, ...]:
        if self.vault is None:
            raise RuntimeError("PDF 加密存储不可用")
        if len(downloaded_paths) != len(post.pdf_files):
            raise RuntimeError("PDF 下载数量与原帖附件数量不一致")
        stored: list[PreparedFile] = []
        for index, (source_file, downloaded_path) in enumerate(
            zip(post.pdf_files, downloaded_paths, strict=True)
        ):
            encrypted_path = self.vault.store(
                f"{storage_topic_id}/attachment-{index + 1:02d}.pdf.dpapi",
                downloaded_path.read_bytes(),
            )
            stored.append(
                PreparedFile(
                    encrypted_path=encrypted_path,
                    name=source_file.name,
                    size=downloaded_path.stat().st_size,
                )
            )
        return tuple(stored)

    @staticmethod
    def _parse_published_at(value: str) -> datetime | None:
        normalized = value.strip().replace("Z", "+00:00")
        if len(normalized) >= 5 and normalized[-5] in {"+", "-"} and normalized[-3] != ":":
            normalized = normalized[:-2] + ":" + normalized[-2:]
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed

    @classmethod
    def _latest_sort_key(cls, post: ExtractedPost) -> tuple[int, datetime, str]:
        published = cls._parse_published_at(post.payload.published_at)
        if published is None:
            return (0, datetime.min.replace(tzinfo=timezone.utc), post.payload.published_at)
        return (1, published.astimezone(timezone.utc), post.payload.published_at)

    def _clear_source_images(self, image_root: Path) -> None:
        if not image_root.exists():
            return
        resolved = image_root.resolve()
        temporary_root = self.paths.temporary.resolve()
        if temporary_root not in resolved.parents:
            raise RuntimeError("拒绝清理应用临时目录之外的路径")
        shutil.rmtree(resolved)
