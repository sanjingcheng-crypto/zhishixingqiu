from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from xingqiu_forwarder.browser import ExtractedPost, SourceFile
from xingqiu_forwarder.models import PostComment, PostPayload, TargetType
from xingqiu_forwarder.paths import AppPaths
from xingqiu_forwarder.renderer import RenderedPage
from xingqiu_forwarder.security import EncryptedFileVault, PlaintextProtector
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.topic_reader import TopicCandidate, TopicScope
from xingqiu_forwarder.v2_pipeline import MultiPlanetPipeline


def app_paths(root: Path) -> AppPaths:
    value = AppPaths(
        root=root,
        database=root / "state.db",
        logs=root / "logs",
        records=root / "records",
        browser_profile=root / "browser",
        temporary=root / "temp",
        diagnostics=root / "diagnostics",
    )
    value.ensure()
    return value


def post(topic_id: str, published: datetime, *, pdf: bool = False) -> ExtractedPost:
    value = PostPayload(
        topic_id=topic_id,
        planet_id="planet-1",
        planet_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        published_at=published.isoformat(timespec="seconds"),
        text=f"正文 {topic_id}",
        source_url=f"https://wx.zsxq.com/group/planet-1/topic/{topic_id}",
    )
    files = (SourceFile("pdf-1", "报告.pdf", 9),) if pdf else ()
    return ExtractedPost(value, (), (), files)


class FakeBrowser:
    def __init__(self, posts: list[ExtractedPost], failing: set[str] | None = None) -> None:
        self.posts = posts
        self.failing = failing or set()
        self.snapshot_calls: list[str] = []

    def discover_owner_topics(self, **_kwargs):
        return tuple(
            TopicCandidate(
                item.payload.topic_id,
                TopicScope(
                    item.payload.planet_id,
                    item.payload.planet_name,
                    item.payload.owner_id,
                    item.payload.owner_name,
                ),
                item.payload.published_at,
                item.payload.text,
            )
            for item in self.posts
        )

    def fetch_owner_posts(self, **_kwargs):
        raise AssertionError("v2 discovery must use TopicReader candidates")

    def fetch_post_snapshot(self, value: ExtractedPost) -> ExtractedPost:
        self.snapshot_calls.append(value.payload.topic_id)
        if value.payload.topic_id in self.failing:
            raise RuntimeError("评论未完整加载")
        full = next(
            item for item in self.posts if item.payload.topic_id == value.payload.topic_id
        )
        payload = PostPayload.from_dict(full.payload.to_dict())
        payload.comments.append(
            PostComment("comment-1", "读者", "12:08", "最新评论")
        )
        return ExtractedPost(payload, full.image_urls, (), full.pdf_files)

    def download_posts_images(self, posts, destination_root: Path):
        return {item.payload.topic_id: [] for item in posts}

    def download_posts_pdfs(self, posts, destination_root: Path):
        result = {}
        for item in posts:
            folder = destination_root / item.payload.topic_id
            folder.mkdir(parents=True, exist_ok=True)
            paths = []
            for index, _source in enumerate(item.pdf_files, start=1):
                path = folder / f"{index}.pdf"
                path.write_bytes(b"%PDF-v2")
                paths.append(path)
            result[item.payload.topic_id] = paths
        return result


@dataclass
class FakeRenderer:
    root: Path

    def render(self, payload: PostPayload, _images) -> list[RenderedPage]:
        assert payload.comments and payload.comments[0].text == "最新评论"
        path = self.root / payload.topic_id / "page-01.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"rendered-comments")
        return [RenderedPage(path, 1080, 1200, 0, 1)]


def configured(root: Path, browser: FakeBrowser, now: datetime):
    paths = app_paths(root)
    storage = Storage(paths.database, PlaintextProtector())
    storage.upsert_monitored_planet("planet-1", "测试星球", "owner-1", "星主")
    target = storage.save_wechat_target("目标好友", TargetType.PERSON)
    route = storage.add_forward_route(
        "planet-1",
        target.target_id,
        enabled=True,
        effective_from=(now - timedelta(days=1)).isoformat(timespec="seconds"),
    )
    storage.set_planet_baseline("planet-1", ["old-topic"], enabled=True)
    vault = EncryptedFileVault(paths.records, paths.temporary, PlaintextProtector())
    pipeline = MultiPlanetPipeline(
        storage,
        paths,
        browser,
        FakeRenderer(paths.records),
        vault,
        now=lambda: now,
    )
    return storage, route, pipeline


def test_new_post_waits_ten_minutes_and_fetches_snapshot_only_when_due(tmp_path: Path) -> None:
    published = datetime(2026, 7, 30, 4, 0, tzinfo=timezone.utc)
    browser = FakeBrowser([post("new-topic", published), post("old-topic", published)])
    storage, _route, pipeline = configured(
        tmp_path, browser, published + timedelta(minutes=9, seconds=59)
    )

    first = pipeline.run()

    assert first.discovered == 1
    assert first.queued == 0
    assert browser.snapshot_calls == []
    candidate = storage.list_topic_candidates()[0]
    assert candidate["status"] == "waiting"

    pipeline.now = lambda: published + timedelta(minutes=10)
    second = pipeline.run()

    assert second.queued == 1
    assert browser.snapshot_calls == ["new-topic"]
    delivery = storage.next_pending_delivery()
    assert delivery is not None
    assert delivery.target_type is TargetType.PERSON


def test_pdf_is_queued_after_comment_image(tmp_path: Path) -> None:
    published = datetime(2026, 7, 30, 4, 0, tzinfo=timezone.utc)
    browser = FakeBrowser([post("pdf-topic", published, pdf=True), post("old-topic", published)])
    storage, _route, pipeline = configured(
        tmp_path, browser, published + timedelta(minutes=11)
    )

    result = pipeline.run()

    assert result.queued == 1
    post_id = storage.next_pending_delivery().post_id
    assert [asset.media_type for asset in storage.post_assets(post_id)] == ["image", "pdf"]


def test_comment_failure_retries_without_blocking_later_article(tmp_path: Path) -> None:
    published = datetime(2026, 7, 30, 4, 0, tzinfo=timezone.utc)
    browser = FakeBrowser(
        [post("good-topic", published + timedelta(seconds=1)), post("bad-topic", published), post("old-topic", published)],
        failing={"bad-topic"},
    )
    storage, _route, pipeline = configured(
        tmp_path, browser, published + timedelta(minutes=11)
    )

    result = pipeline.run()

    assert result.queued == 1
    candidates = {item["topic_id"]: item for item in storage.list_topic_candidates()}
    assert candidates["bad-topic"]["status"] == "retry"
    assert candidates["bad-topic"]["retry_count"] == 1
    assert candidates["good-topic"]["status"] == "queued"


def test_candidate_times_are_normalized_to_utc(tmp_path: Path) -> None:
    published = datetime.fromisoformat("2026-07-30T12:00:00+08:00")
    browser = FakeBrowser([post("new-topic", published), post("old-topic", published)])
    storage, _route, pipeline = configured(
        tmp_path, browser, datetime.fromisoformat("2026-07-30T12:09:59+08:00")
    )

    first = pipeline.run()
    assert first.queued == 0
    assert storage.list_topic_candidates()[0]["eligible_at"] == "2026-07-30T04:10:00+00:00"

    pipeline.now = lambda: datetime.fromisoformat("2026-07-30T12:10:00+08:00")
    second = pipeline.run()
    assert second.queued == 1
