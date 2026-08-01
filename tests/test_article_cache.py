from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from xingqiu_forwarder.article_cache import (
    ARTICLE_CACHE_LIMIT,
    OwnerPostsService,
    load_owner_posts_cache,
    save_owner_posts_cache,
)
from xingqiu_forwarder.browser import ExtractedPost
from xingqiu_forwarder.models import PostPayload
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.topic_reader import TopicCandidate, TopicScope


NOW = datetime(2026, 7, 30, 4, 0, tzinfo=timezone.utc)


class _OpaqueProtector:
    def protect(self, value: bytes) -> bytes:
        return b"OPAQUE:" + value[::-1]

    def unprotect(self, value: bytes) -> bytes:
        if not value.startswith(b"OPAQUE:"):
            raise ValueError("invalid payload")
        return value[7:][::-1]


def _post(topic_id: str, minute: int = 0) -> ExtractedPost:
    return ExtractedPost(
        PostPayload(
            topic_id=topic_id,
            planet_id="group-1",
            planet_name="测试星球",
            owner_id="owner-1",
            owner_name="星主",
            published_at=f"2026-07-30T03:{minute:02d}:00+00:00",
            text=f"文章正文 {topic_id}",
        ),
        (),
        (),
    )


def _candidates(posts) -> tuple[TopicCandidate, ...]:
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
        for post in posts
    )


def _context(tmp_path, *, protector=None):
    storage = Storage(
        tmp_path / "state.db",
        protector or PlaintextProtector(),
    )
    for key, value in {
        "skill_user_id": "account-1",
        "planet_id": "group-1",
        "planet_name": "测试星球",
        "owner_id": "owner-1",
        "owner_name": "星主",
        "skill_interval": 2,
    }.items():
        storage.set_setting(key, value)
    return SimpleNamespace(
        storage=storage,
        zsxq=Mock(),
        paths=SimpleNamespace(),
    )


def _save_cache(context, posts, *, checked_at: datetime, observed=None):
    return save_owner_posts_cache(
        context,
        "account-1",
        "group-1",
        tuple(posts),
        tuple(observed or [post.payload.topic_id for post in posts]),
        checked_at.isoformat(timespec="seconds"),
    )


def test_article_cache_is_encrypted_and_scoped_by_account_and_planet(tmp_path) -> None:
    context = _context(tmp_path, protector=_OpaqueProtector())
    _save_cache(context, [_post("topic-secret")], checked_at=NOW)

    with sqlite3.connect(context.storage.database) as connection:
        raw = connection.execute(
            "SELECT payload FROM article_list_cache WHERE account_id=? AND planet_id=?",
            ("account-1", "group-1"),
        ).fetchone()[0]

    assert b"topic-secret" not in bytes(raw)
    cache = load_owner_posts_cache(context, "account-1", "group-1")
    assert cache is not None
    assert [post.payload.topic_id for post in cache.posts] == ["topic-secret"]
    assert load_owner_posts_cache(context, "account-2", "group-1") is None
    assert load_owner_posts_cache(context, "account-1", "group-2") is None


def test_corrupt_cache_is_removed_for_automatic_rebuild(tmp_path) -> None:
    context = _context(tmp_path, protector=_OpaqueProtector())
    _save_cache(context, [_post("topic-1")], checked_at=NOW)
    with sqlite3.connect(context.storage.database) as connection:
        connection.execute(
            "UPDATE article_list_cache SET payload=? WHERE account_id=? AND planet_id=?",
            (b"broken", "account-1", "group-1"),
        )

    assert context.storage.get_article_list_cache("account-1", "group-1") is None
    with sqlite3.connect(context.storage.database) as connection:
        count = connection.execute("SELECT COUNT(*) FROM article_list_cache").fetchone()[0]
    assert count == 0


def test_fresh_cache_avoids_both_lightweight_and_browser_requests(tmp_path) -> None:
    context = _context(tmp_path)
    _save_cache(context, [_post("topic-1")], checked_at=NOW - timedelta(minutes=1))
    browser = Mock()

    result = OwnerPostsService(
        context,
        browser_factory=Mock(return_value=browser),
        now=lambda: NOW,
    ).load()

    assert result.status == "cached"
    context.zsxq.owner_topic_ids.assert_not_called()
    browser.discover_owner_topics.assert_not_called()


def test_stale_unchanged_cache_only_runs_lightweight_check(tmp_path) -> None:
    context = _context(tmp_path)
    _save_cache(context, [_post("topic-1")], checked_at=NOW - timedelta(minutes=3))
    browser = Mock()
    browser.discover_owner_topics.return_value = _candidates([_post("topic-1")])

    result = OwnerPostsService(
        context,
        browser_factory=Mock(return_value=browser),
        now=lambda: NOW,
    ).load()

    assert result.status == "unchanged"
    context.zsxq.owner_topic_ids.assert_not_called()
    browser.discover_owner_topics.assert_called_once()


def test_recent_monitor_result_is_reused_without_duplicate_cli_request(tmp_path) -> None:
    context = _context(tmp_path)
    _save_cache(
        context,
        [_post("topic-1")],
        checked_at=NOW - timedelta(minutes=3),
        observed=["topic-1"],
    )
    context.storage.set_setting(
        "owner_topic_observed_scope",
        {
            "account_id": "account-1",
            "group_id": "group-1",
            "owner_id": "owner-1",
            "topic_ids": ["topic-1"],
            "at": (NOW - timedelta(seconds=30)).isoformat(timespec="seconds"),
        },
    )
    browser = Mock()

    result = OwnerPostsService(
        context,
        browser_factory=Mock(return_value=browser),
        now=lambda: NOW,
    ).load()

    assert result.status == "unchanged"
    context.zsxq.owner_topic_ids.assert_not_called()
    browser.discover_owner_topics.assert_not_called()


def test_first_load_builds_cache_with_one_full_browser_fetch(tmp_path) -> None:
    context = _context(tmp_path)
    browser = Mock()
    browser.discover_owner_topics.return_value = _candidates([_post("topic-1")])

    result = OwnerPostsService(
        context,
        browser_factory=Mock(return_value=browser),
        now=lambda: NOW,
    ).load()

    assert result.status == "full"
    assert result.had_cache is False
    browser.discover_owner_topics.assert_called_once()
    cache = load_owner_posts_cache(context, "account-1", "group-1")
    assert cache is not None
    assert [post.payload.topic_id for post in cache.posts] == ["topic-1"]


def test_first_load_uses_official_cli_without_web_topic_dom(tmp_path) -> None:
    context = _context(tmp_path)
    context.paths.ensure = Mock()
    context.zsxq.owner_topics.return_value = [
        {
            "topic_id": "cli-topic",
            "type": "talk",
            "title": "CLI 文章",
            "content": "正文",
            "create_time": "2026-07-30T03:10:00+00:00",
            "owner": {"user_id": "owner-1", "name": "星主"},
            "images": [],
            "files": [],
        }
    ]
    context.zsxq.owner_topic_ids.return_value = ["cli-topic"]

    result = OwnerPostsService(context, now=lambda: NOW).load()

    assert result.status == "full"
    assert [post.payload.topic_id for post in result.posts] == ["cli-topic"]
    context.zsxq.owner_topics.assert_called_once_with(
        "group-1", "owner-1", limit=30
    )


def test_new_topic_triggers_one_browser_fetch_and_incremental_merge(tmp_path) -> None:
    context = _context(tmp_path)
    cached = [_post(f"topic-{index}", index) for index in range(20)]
    _save_cache(
        context,
        cached,
        checked_at=NOW - timedelta(minutes=3),
        observed=[post.payload.topic_id for post in cached],
    )
    browser = Mock()
    browser.discover_owner_topics.return_value = _candidates([_post("topic-20", 20), *cached])

    result = OwnerPostsService(
        context,
        browser_factory=Mock(return_value=browser),
        now=lambda: NOW,
    ).load()

    assert result.status == "updated"
    assert result.new_count == 1
    assert len(result.posts) == ARTICLE_CACHE_LIMIT
    assert result.posts[0].payload.topic_id == "topic-20"
    assert "topic-0" not in {post.payload.topic_id for post in result.posts}
    browser.discover_owner_topics.assert_called_once()


def test_lightweight_failure_preserves_existing_cache(tmp_path) -> None:
    context = _context(tmp_path)
    _save_cache(context, [_post("topic-1")], checked_at=NOW - timedelta(minutes=3))
    browser = Mock()
    browser.discover_owner_topics.side_effect = RuntimeError("网络暂不可用")

    with pytest.raises(RuntimeError, match="网络暂不可用"):
        OwnerPostsService(
            context,
            browser_factory=Mock(return_value=browser),
            now=lambda: NOW,
        ).load()

    cache = load_owner_posts_cache(context, "account-1", "group-1")
    assert cache is not None
    assert [post.payload.topic_id for post in cache.posts] == ["topic-1"]
    browser.discover_owner_topics.assert_called_once()


def test_force_full_refresh_bypasses_fresh_cache(tmp_path) -> None:
    context = _context(tmp_path)
    _save_cache(context, [_post("topic-1")], checked_at=NOW)
    browser = Mock()
    browser.discover_owner_topics.return_value = _candidates([_post("topic-2", 2)])

    result = OwnerPostsService(
        context,
        browser_factory=Mock(return_value=browser),
        now=lambda: NOW,
    ).load(force_full=True)

    assert result.status == "full"
    assert [post.payload.topic_id for post in result.posts] == ["topic-2"]
    browser.discover_owner_topics.assert_called_once()
