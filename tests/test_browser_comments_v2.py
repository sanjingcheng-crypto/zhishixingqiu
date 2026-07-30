from __future__ import annotations

from xingqiu_forwarder.browser import ExtractedPost, KnowledgePlanetBrowser
from xingqiu_forwarder.models import PostPayload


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


def test_snapshot_extracts_first_level_and_nested_comments_without_avatars() -> None:
    html = """
    <app-topic>
      <div class="talk-content-container">编辑后的正文</div>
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

    result = KnowledgePlanetBrowser.extract_post_snapshot_from_html(html, fallback())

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
