from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from xingqiu_forwarder.browser import (
    BrowserExtractionError,
    ExtractedPost,
    KnowledgePlanetBrowser,
)
from xingqiu_forwarder.models import PostPayload
from xingqiu_forwarder.topic_reader import TopicCandidate, TopicScope
from xingqiu_forwarder.zsxq_cli import ZsxqCliError


def fallback() -> ExtractedPost:
    return ExtractedPost(
        PostPayload(
            topic_id="topic-1",
            planet_id="planet-1",
            planet_name="测试星球",
            owner_id="owner-1",
            owner_name="星主",
            published_at="2026-07-30T12:00:00+08:00",
            text="旧正文",
            source_url="https://wx.zsxq.com/group/planet-1/topic/topic-1",
            source_images=["https://img.example/body.png"],
        ),
        ("https://img.example/body.png",),
        (),
    )


def candidate() -> TopicCandidate:
    post = fallback().payload
    return TopicCandidate(
        post.topic_id,
        TopicScope(post.planet_id, post.planet_name, post.owner_id, post.owner_name),
        post.published_at,
        post.text,
    )


def test_browser_exposes_source_independent_topic_candidates() -> None:
    cli = Mock()
    cli.owner_topics.return_value = [
        {
            "topic_id": "topic-1",
            "owner": {"user_id": "owner-1"},
            "create_time": "2026-08-01T12:00:00+08:00",
            "content": "列表摘要",
        }
    ]
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    browser.cli = cli

    result = browser.discover_owner_topics(
        "planet-1", "测试星球", "owner-1", "星主", limit=30
    )

    assert result == (
        TopicCandidate(
            "topic-1",
            TopicScope("planet-1", "测试星球", "owner-1", "星主"),
            "2026-08-01T12:00:00+08:00",
            "列表摘要",
        ),
    )


def test_owner_post_cli_failure_is_not_hidden_by_webpage_fallback() -> None:
    cli = Mock()
    cli.owner_topics.side_effect = RuntimeError("CLI authorization expired")
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    browser.cli = cli
    browser.configure_browser_runtime = Mock()

    with pytest.raises(RuntimeError, match="authorization expired"):
        browser.discover_owner_topics("planet-1", "测试星球", "owner-1", "星主")

    browser.configure_browser_runtime.assert_not_called()


def test_owner_post_skill_permission_uses_webpage_fallback() -> None:
    cli = Mock()
    cli.owner_topics.side_effect = ZsxqCliError(
        "error: get_group_topics: MCP tool error: planet Skill permission is not enabled"
    )
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    expected = [fallback()]
    browser.cli = cli
    browser._fetch_owner_posts_from_web = Mock(return_value=expected)

    result = browser.discover_owner_topics(
        "planet-1", "测试星球", "owner-1", "星主", limit=5
    )

    assert [item.topic_id for item in result] == ["topic-1"]
    browser._fetch_owner_posts_from_web.assert_called_once_with(
        group_id="planet-1",
        group_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        limit=5,
    )


def test_snapshot_uses_cli_detail_and_comments_without_webpage_dom() -> None:
    cli = Mock()
    cli.topic_info.return_value = {
        "topic_id": "topic-1",
        "type": "talk",
        "content": "CLI 最新正文",
        "create_time": "2026-07-30T12:00:00+08:00",
        "owner": {"user_id": "owner-1", "name": "星主"},
        "images": [{"original": {"url": "https://img.example/latest.png"}}],
        "files": [],
    }
    cli.topic_comments.return_value = [
        {
            "comment_id": "c1",
            "text": "一级评论",
            "create_time": "2026-07-30T12:05:00+08:00",
            "owner": {"name": "小王"},
            "images": [{"url": "https://img.example/comment.png"}],
            "replies": [
                {
                    "comment_id": "c2",
                    "content": "楼中楼",
                    "author": {"name": "小李"},
                    "replied_comment": {"owner": {"name": "小王"}, "text": "一级评论"},
                }
            ],
        }
    ]
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    browser.cli = cli
    browser.configure_browser_runtime = Mock()

    result = browser.read_topic_snapshot(candidate())

    assert result.payload.text == "CLI 最新正文"
    assert [comment.comment_id for comment in result.payload.comments] == ["c1", "c2"]
    assert result.payload.comments[1].depth == 1
    assert result.payload.comments[1].reply_to == "小王"
    assert result.payload.comments[1].quote == "一级评论"
    assert result.image_urls == (
        "https://img.example/latest.png",
        "https://img.example/comment.png",
    )
    browser.configure_browser_runtime.assert_not_called()


def test_snapshot_skill_permission_uses_webpage_fallback() -> None:
    cli = Mock()
    cli.topic_info.side_effect = ZsxqCliError(
        "error: get_topic_detail: MCP tool error: planet Skill permission is not enabled"
    )
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    expected = fallback()
    browser.cli = cli
    browser._fetch_post_snapshot_from_web = Mock(return_value=expected)

    result = browser.read_topic_snapshot(candidate())

    assert result == expected
    browser._fetch_post_snapshot_from_web.assert_called_once()


def test_cli_and_web_snapshot_normalization_share_the_same_domain_contract() -> None:
    value = candidate()
    cli = Mock()
    cli.topic_info.return_value = {
        "topic_id": "topic-1",
        "content": "完整正文",
        "create_time": value.published_at,
        "owner": {"user_id": "owner-1", "name": "星主"},
        "images": [],
        "files": [],
    }
    cli.topic_comments.return_value = [
        {
            "comment_id": "c1",
            "text": "一级评论",
            "create_time": "2026-07-30T12:05:00+08:00",
            "owner": {"name": "小王"},
            "images": [{"url": "https://img.example/comment.png"}],
        }
    ]
    cli_browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    cli_browser.cli = cli
    cli_snapshot = cli_browser.read_topic_snapshot(value)
    web_snapshot = KnowledgePlanetBrowser.extract_post_snapshot_from_html(
        """
        <app-topic>
          <div class="talk-content-container">完整正文</div>
          <div class="comment-item" data-comment-id="c1">
            <span class="author">小王</span>
            <time datetime="2026-07-30T12:05:00+08:00"></time>
            <div class="comment-content">一级评论</div>
            <img src="https://img.example/comment.png">
          </div>
        </app-topic>
        """,
        value,
    )

    assert cli_snapshot.payload.text == web_snapshot.payload.text
    assert [item.to_dict() for item in cli_snapshot.payload.comments] == [
        item.to_dict() for item in web_snapshot.payload.comments
    ]
    assert cli_snapshot.image_urls == web_snapshot.image_urls
    assert cli_snapshot.pdf_files == web_snapshot.pdf_files
    assert cli_snapshot.unsupported_attachments == web_snapshot.unsupported_attachments


def test_cli_snapshot_rejects_list_summary_when_detail_has_no_body() -> None:
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    browser.cli = Mock()
    browser.cli.topic_info.return_value = {"topic_id": "topic-1"}

    with pytest.raises(BrowserExtractionError, match="缺少完整正文"):
        browser.read_topic_snapshot(candidate())


def test_web_snapshot_rejects_list_summary_when_detail_has_no_body() -> None:
    with pytest.raises(BrowserExtractionError, match="缺少完整正文"):
        KnowledgePlanetBrowser.extract_post_snapshot_from_html(
            "<app-topic></app-topic>", candidate()
        )


def test_posts_without_remote_assets_skip_browser_runtime(tmp_path) -> None:
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    browser.configure_browser_runtime = Mock()
    post = fallback()
    post = ExtractedPost(post.payload, (), (), ())

    assert browser.download_posts_images([post], tmp_path / "images") == {"topic-1": []}
    assert browser.download_posts_pdfs([post], tmp_path / "pdfs") == {"topic-1": []}
    browser.configure_browser_runtime.assert_not_called()


def test_snapshot_extracts_first_level_and_nested_comments_without_avatars() -> None:
    html = """
    <app-topic>
      <div class="talk-content-container">
        编辑后的正文
        <img src="https://img.example/body.png">
      </div>
      <div class="comment-item" data-comment-id="c1">
        <span class="author">小王</span><time datetime="2026-07-30T12:05:00+08:00"></time>
        <div class="comment-content">一级评论 😊 <a href="https://example.com">链接</a></div>
        <img class="avatar" src="https://img.example/avatar.png">
        <img src="https://img.example/comment.png">
        <div class="reply-item" data-comment-id="c2">
          <span class="author">小李</span><span class="time">12:06</span>
          <div class="reply-content">回复 小王：楼中楼</div>
          <div class="quote">引用内容</div>
          <a href="https://files.example/audio.mp3">留言音频.mp3</a>
        </div>
      </div>
    </app-topic>
    """

    result = KnowledgePlanetBrowser.extract_post_snapshot_from_html(html, candidate())

    assert result.payload.text == "编辑后的正文"
    assert [comment.comment_id for comment in result.payload.comments] == ["c1", "c2"]
    assert result.payload.comments[1].depth == 1
    assert result.payload.comments[1].reply_to == "小王"
    assert result.payload.comments[1].quote == "引用内容"
    assert result.payload.comments[1].attachments == (
        {"name": "留言音频.mp3", "type": "mp3"},
    )
    assert "https://img.example/avatar.png" not in result.image_urls
    assert result.image_urls == (
        "https://img.example/body.png",
        "https://img.example/comment.png",
    )
