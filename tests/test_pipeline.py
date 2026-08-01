from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from xingqiu_forwarder.browser import ExtractedPost, SourceFile
from xingqiu_forwarder.models import PostPayload, PostState
from xingqiu_forwarder.paths import AppPaths
from xingqiu_forwarder.pipeline import DetectionPipeline
from xingqiu_forwarder.renderer import RenderedPage
from xingqiu_forwarder.security import EncryptedFileVault, PlaintextProtector
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.topic_reader import TopicCandidate, TopicScope


def paths(tmp_path: Path) -> AppPaths:
    return AppPaths(
        root=tmp_path,
        database=tmp_path / "state.db",
        logs=tmp_path / "logs",
        records=tmp_path / "records",
        browser_profile=tmp_path / "browser",
        temporary=tmp_path / "temp",
        diagnostics=tmp_path / "diagnostics",
    )


def extracted(topic_id: str, attachment: str | None = None) -> ExtractedPost:
    payload = PostPayload(
        topic_id=topic_id,
        planet_id="planet",
        planet_name="测试星球",
        owner_id="owner",
        owner_name="星主",
        published_at="2026-07-29T12:00:00+08:00",
        text=f"正文 {topic_id}",
    )
    return ExtractedPost(payload, (), (attachment,) if attachment else ())


class FakeBrowser:
    def __init__(self, posts: list[ExtractedPost]) -> None:
        self.posts = posts

    def discover_owner_topics(self, **_kwargs):
        return tuple(
            TopicCandidate(
                post.payload.topic_id,
                TopicScope(
                    post.payload.planet_id,
                    post.payload.planet_name,
                    post.payload.owner_id,
                    post.payload.owner_name,
                ),
                post.payload.published_at,
                post.payload.text,
            )
            for post in self.posts
        )

    def read_topic_snapshot(self, candidate: TopicCandidate) -> ExtractedPost:
        return next(
            (post for post in self.posts if post.payload.topic_id == candidate.topic_id),
            ExtractedPost(
                PostPayload(
                    candidate.topic_id,
                    candidate.scope.planet_id,
                    candidate.scope.planet_name,
                    candidate.scope.owner_id,
                    candidate.scope.owner_name,
                    candidate.published_at,
                    candidate.summary,
                ),
                (),
                (),
            ),
        )

    def download_posts_images(self, posts, destination_root: Path):
        return {post.payload.topic_id: [] for post in posts}

    def download_posts_pdfs(self, posts, destination_root: Path):
        results = {}
        for post in posts:
            topic_root = destination_root / post.payload.topic_id
            topic_root.mkdir(parents=True, exist_ok=True)
            paths = []
            for index, source_file in enumerate(post.pdf_files, start=1):
                path = topic_root / f"{index:02d}-{source_file.name}"
                path.write_bytes(b"%PDF-test-" + str(index).encode())
                paths.append(path)
            results[post.payload.topic_id] = paths
        return results


@dataclass
class FakeRenderer:
    root: Path

    def render(self, payload: PostPayload, _image_paths) -> list[RenderedPage]:
        encrypted = self.root / f"{payload.topic_id}.bin"
        encrypted.parent.mkdir(parents=True, exist_ok=True)
        encrypted.write_bytes(b"encrypted")
        return [RenderedPage(encrypted, 1080, 1200, 0, 1)]


def configured_storage(app_paths: AppPaths) -> Storage:
    app_paths.ensure()
    storage = Storage(app_paths.database, PlaintextProtector())
    storage.add_target_group("群一")
    storage.set_setting("planet_id", "planet")
    storage.set_setting("planet_name", "测试星球")
    storage.set_setting("owner_id", "owner")
    storage.set_setting("owner_name", "星主")
    return storage


def test_first_browser_check_initializes_baseline_without_queue(tmp_path: Path) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    pipeline = DetectionPipeline(
        storage,
        app_paths,
        FakeBrowser([extracted("old-topic")]),
        FakeRenderer(app_paths.records),
    )

    result = pipeline.run_browser_check()

    assert result.status == "baseline_initialized"
    assert storage.get_setting("known_topic_ids") == ["old-topic"]
    assert storage.get_setting("known_topic_baseline_initialized") is True
    assert storage.next_pending_delivery() is None


def test_new_post_after_empty_initialized_baseline_is_queued(tmp_path: Path) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    storage.set_setting("known_topic_ids", [])
    storage.set_setting("known_topic_baseline_initialized", True)
    pipeline = DetectionPipeline(
        storage,
        app_paths,
        FakeBrowser([extracted("first-topic")]),
        FakeRenderer(app_paths.records),
    )

    result = pipeline.run_browser_check(
        now=datetime(2026, 7, 29, 5, 0, tzinfo=timezone.utc)
    )

    assert result.status == "processed"
    assert result.queued == 1
    pending = storage.next_pending_delivery()
    assert pending is not None and pending.topic_id == "first-topic"


def test_new_posts_queue_oldest_first_and_mark_unsupported(tmp_path: Path) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    storage.set_setting("known_topic_ids", ["old-topic"])
    browser = FakeBrowser(
        [
            extracted("newest-video", "video"),
            extracted("newer-topic"),
            extracted("old-topic"),
        ]
    )
    pipeline = DetectionPipeline(storage, app_paths, browser, FakeRenderer(app_paths.records))

    result = pipeline.run_browser_check(now=datetime(2026, 7, 29, 5, 0, tzinfo=timezone.utc))

    assert result.status == "processed"
    assert result.queued == 1
    assert result.needs_attention == 1
    pending = storage.next_pending_delivery()
    assert pending is not None and pending.topic_id == "newer-topic"
    attention_id = next(
        item.post_id
        for item in storage.delivery_states(storage.enqueue_attention_post(extracted("newest-video", "video").payload, "x"))
    )
    assert storage.get_post_state(attention_id) is PostState.NEEDS_ATTENTION


def test_manual_send_prepares_latest_owner_post_without_queueing(tmp_path: Path) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    older = extracted("older-topic")
    newer = ExtractedPost(
        PostPayload(
            topic_id="newer-topic",
            planet_id="planet",
            planet_name="测试星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T13:00:00+08:00",
            text="最新正文",
        ),
        (),
        (),
    )
    pipeline = DetectionPipeline(
        storage,
        app_paths,
        FakeBrowser([older, newer]),
        FakeRenderer(app_paths.records),
    )

    preparation = pipeline.prepare_latest_manual_send()

    assert preparation.payload.topic_id == "newer-topic"
    assert preparation.queue_topic_id.startswith("newer-topic#manual#")
    assert len(preparation.pages) == 1
    assert storage.next_pending_delivery() is None


def test_manual_send_can_prepare_a_selected_owner_post(tmp_path: Path) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    older = extracted("older-topic")
    newer = ExtractedPost(
        PostPayload(
            topic_id="newer-topic",
            planet_id="planet",
            planet_name="测试星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T13:00:00+08:00",
            text="最新正文",
        ),
        (),
        (),
    )
    pipeline = DetectionPipeline(
        storage,
        app_paths,
        FakeBrowser([older, newer]),
        FakeRenderer(app_paths.records),
    )

    preparation = pipeline.prepare_manual_send("older-topic")

    assert preparation.payload.topic_id == "older-topic"
    assert preparation.queue_topic_id.startswith("older-topic#manual#")


def test_selected_cached_post_skips_fragile_topic_stream_reload(tmp_path: Path) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    cached = extracted("cached-topic")
    browser = FakeBrowser([])
    browser.discover_owner_topics = Mock(side_effect=RuntimeError("主题流页面结构变化"))
    pipeline = DetectionPipeline(
        storage,
        app_paths,
        browser,
        FakeRenderer(app_paths.records),
    )

    preparation = pipeline.prepare_manual_send(
        "cached-topic",
        selected_post=FakeBrowser([cached]).discover_owner_topics()[0],
    )

    assert preparation.payload.topic_id == "cached-topic"
    browser.discover_owner_topics.assert_not_called()


def test_manual_refetch_of_changed_topic_creates_new_snapshot_and_send_session(
    tmp_path: Path,
) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    cached = extracted("topic-1")
    first_post_id = storage.enqueue_manual_post(
        cached.payload,
        "topic-1#manual#original",
        [("records/original.bin", 1080, 1200)],
    )
    changed = ExtractedPost(
        PostPayload.from_dict({**cached.payload.to_dict(), "text": "重新获取后的完整正文"}),
        (),
        (),
    )
    pipeline = DetectionPipeline(
        storage,
        app_paths,
        FakeBrowser([changed]),
        FakeRenderer(app_paths.records),
    )

    preparation = pipeline.prepare_manual_send(
        "topic-1", selected_post=FakeBrowser([cached]).discover_owner_topics()[0]
    )
    changed_post_id = storage.enqueue_manual_post(
        preparation.payload,
        preparation.queue_topic_id,
        [
            (str(page.encrypted_path), page.width, page.height)
            for page in preparation.pages
        ],
    )

    assert changed_post_id != first_post_id
    assert storage.get_post_payload(first_post_id).text == cached.payload.text
    assert storage.get_post_payload(changed_post_id).text == "重新获取后的完整正文"
    assert (
        storage.get_post_content_snapshot(first_post_id).snapshot_id
        != storage.get_post_content_snapshot(changed_post_id).snapshot_id
    )


def test_pdf_post_prepares_original_files_without_rendering_images(tmp_path: Path) -> None:
    app_paths = paths(tmp_path)
    storage = configured_storage(app_paths)
    payload = extracted("pdf-topic").payload
    pdf_post = ExtractedPost(
        payload,
        (),
        (),
        (
            SourceFile("file-1", "报告一.pdf", 10),
            SourceFile("file-2", "报告二.pdf", 20),
        ),
    )
    renderer = FakeRenderer(app_paths.records)
    vault = EncryptedFileVault(
        app_paths.records,
        app_paths.temporary,
        PlaintextProtector(),
    )
    pipeline = DetectionPipeline(
        storage,
        app_paths,
        FakeBrowser([pdf_post]),
        renderer,
        vault,
    )

    preparation = pipeline.prepare_manual_send("pdf-topic")

    assert preparation.pages == ()
    assert [item.name for item in preparation.files] == ["报告一.pdf", "报告二.pdf"]
    assert [vault.read(item.encrypted_path) for item in preparation.files] == [
        b"%PDF-test-1",
        b"%PDF-test-2",
    ]
    assert not list(app_paths.records.rglob("*.png.dpapi"))
