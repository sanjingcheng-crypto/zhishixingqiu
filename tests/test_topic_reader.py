from __future__ import annotations

from unittest.mock import Mock

import pytest

from xingqiu_forwarder.topic_reader import (
    CliTopicAdapter,
    TopicCandidate,
    TopicReader,
    TopicScope,
    TopicSnapshot,
    WebTopicAdapter,
)
from xingqiu_forwarder.browser import ExtractedPost
from xingqiu_forwarder.models import PostPayload
from xingqiu_forwarder.zsxq_cli import ZsxqCliError


def test_topic_reader_prefers_cli_without_touching_web() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    expected = (
        TopicCandidate(
            topic_id="topic-1",
            scope=scope,
            published_at="2026-08-01T12:00:00+08:00",
            summary="列表摘要不能直接发送",
        ),
    )
    cli = Mock()
    cli.discover.return_value = expected
    web = Mock()
    reader = TopicReader(cli=cli, web=web)

    result = reader.discover(scope, limit=30)

    assert result == expected
    cli.discover.assert_called_once_with(scope, limit=30)
    web.discover.assert_not_called()


def test_topic_reader_falls_back_only_for_skill_permission_limit() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    expected = (
        TopicCandidate("topic-1", scope, "2026-08-01T12:00:00+08:00", "摘要"),
    )
    cli = Mock()
    cli.discover.side_effect = ZsxqCliError(
        "MCP tool error: planet Skill permission is not enabled"
    )
    web = Mock()
    web.discover.return_value = expected
    reader = TopicReader(cli=cli, web=web)

    assert reader.discover(scope, limit=12) == expected
    web.discover.assert_called_once_with(scope, limit=12)


def test_topic_reader_reports_timeout_without_switching_source() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    cli = Mock()
    cli.discover.side_effect = TimeoutError("CLI timed out")
    web = Mock()
    reader = TopicReader(cli=cli, web=web)

    with pytest.raises(TimeoutError, match="CLI timed out"):
        reader.discover(scope)

    web.discover.assert_not_called()


def test_topic_reader_uses_web_when_cli_is_not_configured() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    expected = (TopicCandidate("topic-1", scope, "", "摘要"),)
    web = Mock()
    web.discover.return_value = expected

    assert TopicReader(cli=None, web=web).discover(scope) == expected


def test_cli_adapter_normalizes_topic_list_into_candidates() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    cli = Mock()
    cli.owner_topics.return_value = [
        {
            "topic_id": "topic-1",
            "owner": {"user_id": "owner-1"},
            "create_time": "2026-08-01T12:00:00+08:00",
            "title": "标题",
            "content": "列表摘要",
        },
        {"topic_id": "other-owner", "owner": {"user_id": "owner-2"}},
    ]

    result = CliTopicAdapter(cli).discover(scope, limit=30)

    assert result == (
        TopicCandidate(
            "topic-1",
            scope,
            "2026-08-01T12:00:00+08:00",
            "标题\n\n列表摘要",
        ),
    )
    cli.owner_topics.assert_called_once_with("planet-1", "owner-1", limit=30)


def test_web_adapter_returns_the_same_candidate_contract() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    fetch = Mock(
        return_value=[
            ExtractedPost(
                PostPayload(
                    topic_id="topic-1",
                    planet_id="planet-1",
                    planet_name="测试星球",
                    owner_id="owner-1",
                    owner_name="星主",
                    published_at="2026-08-01T12:00:00+08:00",
                    text="标题\n\n列表摘要",
                ),
                (),
                (),
            )
        ]
    )

    result = WebTopicAdapter(fetch).discover(scope, limit=30)

    assert result == (
        TopicCandidate(
            "topic-1",
            scope,
            "2026-08-01T12:00:00+08:00",
            "标题\n\n列表摘要",
        ),
    )
    fetch.assert_called_once_with(
        group_id="planet-1",
        group_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        limit=30,
    )


def test_snapshot_reader_prefers_cli_and_only_permission_limit_uses_web() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    candidate = TopicCandidate("topic-1", scope, "", "摘要")
    expected = TopicSnapshot(
        PostPayload(
            "topic-1", "planet-1", "测试星球", "owner-1", "星主", "", "完整正文"
        ),
        (),
        (),
    )
    cli = Mock()
    cli.read_snapshot.return_value = expected
    web = Mock()
    reader = TopicReader(cli=cli, web=web)

    assert reader.read_snapshot(candidate) == expected
    web.read_snapshot.assert_not_called()

    cli.read_snapshot.side_effect = ZsxqCliError(
        "MCP tool error: planet Skill permission is not enabled"
    )
    web.read_snapshot.return_value = expected
    assert reader.read_snapshot(candidate) == expected


def test_snapshot_timeout_is_reported_without_web_fallback() -> None:
    scope = TopicScope("planet-1", "测试星球", "owner-1", "星主")
    candidate = TopicCandidate("topic-1", scope, "", "摘要")
    cli = Mock()
    cli.read_snapshot.side_effect = TimeoutError("snapshot timed out")
    web = Mock()

    with pytest.raises(TimeoutError, match="snapshot timed out"):
        TopicReader(cli=cli, web=web).read_snapshot(candidate)
    web.read_snapshot.assert_not_called()
