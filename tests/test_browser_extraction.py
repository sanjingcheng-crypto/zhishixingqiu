from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from playwright.sync_api import sync_playwright

from xingqiu_forwarder.browser import (
    BrowserExtractionError,
    BrowserLoginRequired,
    BrowserMembershipRequired,
    GROUP_URL,
    LOGIN_URL,
    KnowledgePlanetBrowser,
    SourceFile,
)
from xingqiu_forwarder.topic_reader import TopicCandidate, TopicScope


HTML = """
<main>
  <app-topic type="flow" data-topic-id="topic1001" data-author-name="星辰">
    <div><span class="role owner">星主</span></div>
    <time class="date" datetime="2026-07-29T12:00:00+08:00">今天 12:00</time>
    <div class="talk-content-container">
      第一段\n第二段
      <a href="https://example.com/report">报告链接</a>
      <img src="https://img.example/thumb.jpg" data-original="https://img.example/original.jpg">
    </div>
  </app-topic>
  <app-topic type="flow" data-topic-id="topic1002" data-author-name="其他作者">
    <div><span class="role owner">星主</span></div>
    <span class="date">2026-07-29 11:00</span>
    <div class="talk-content-container">不应提取</div>
  </app-topic>
  <app-topic type="question" data-topic-id="topic1003" data-author-name="星辰">
    <div><span class="role owner">星主</span></div>
    <span class="date">2026-07-29 10:00</span>
    <div class="talk-content-container">提问不应提取</div>
  </app-topic>
  <app-topic type="flow" data-topic-id="topic1004" data-author-name="星辰">
    <div><span class="role owner">星主</span></div>
    <span class="date">2026-07-29 09:00</span>
    <div class="talk-content-container">包含视频</div>
    <video></video>
  </app-topic>
</main>
"""


def test_extracts_only_exact_owner_flow_topics() -> None:
    browser_root = Path(__file__).resolve().parents[1] / "vendor" / "playwright-browsers"
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_root)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(HTML)
            posts = KnowledgePlanetBrowser.extract_recent_owner_posts_from_page(
                page,
                group_id="48884252548158",
                group_name="AI量化漫步研究院",
                owner_id="212541845122141",
                owner_name="星辰",
            )
        finally:
            browser.close()

    assert [post.payload.topic_id for post in posts] == ["topic1001", "topic1004"]
    assert posts[0].payload.text.startswith("第一段")
    assert posts[0].image_urls == ("https://img.example/original.jpg",)
    assert posts[0].payload.links == [{"title": "报告链接", "url": "https://example.com/report"}]
    assert posts[1].unsupported_attachments == ("video",)


def test_extracts_topic_id_from_page_api_metadata_when_dom_has_no_id() -> None:
    browser_root = Path(__file__).resolve().parents[1] / "vendor" / "playwright-browsers"
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_root)
    html = """
    <app-topic type="flow" data-author-name="星辰">
      <div><span class="role owner">星主</span><span>星辰</span></div>
      <span class="date">2026-03-04 08:16</span>
      <div class="talk-content-container">最新正文</div>
    </app-topic>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            posts = KnowledgePlanetBrowser.extract_recent_owner_posts_from_page(
                page,
                group_id="48884252548158",
                group_name="AI量化漫步研究院",
                owner_id="212541845122141",
                owner_name="星辰",
                api_topics=[
                    {
                        "topic_id": "55188425414588214",
                        "author": "星辰",
                        "published_at": "2026-03-04T08:16:52.257+0800",
                    }
                ],
            )
        finally:
            browser.close()

    assert [post.payload.topic_id for post in posts] == ["55188425414588214"]


def test_official_cli_topics_do_not_depend_on_webpage_topic_dom() -> None:
    cli = Mock()
    cli.topic_info.return_value = (
            {
                "topic_id": "topic-1",
                "type": "talk",
                "title": "标题",
                "content": "正文 https://example.com/source",
                "create_time": "2026-07-30T10:32:43.570+0800",
                "owner": {"user_id": "owner-1", "name": "星主"},
                "images": [{"original": {"url": "https://example.com/a.png"}}],
                "files": [
                    {"file_id": "file-1", "name": "报告.pdf", "size": 123}
                ],
            }
    )
    cli.topic_comments.return_value = []
    browser = KnowledgePlanetBrowser.__new__(KnowledgePlanetBrowser)
    browser.cli = cli
    posts = [browser.read_topic_snapshot(TopicCandidate(
        "topic-1",
        TopicScope("group-1", "测试星球", "owner-1", "星主"),
        "2026-07-30T10:32:43.570+0800",
        "列表摘要",
    ))]

    assert [post.payload.topic_id for post in posts] == ["topic-1"]
    assert posts[0].payload.text == "标题\n\n正文 https://example.com/source"
    assert posts[0].image_urls == ("https://example.com/a.png",)
    assert [item.name for item in posts[0].pdf_files] == ["报告.pdf"]
    assert posts[0].unsupported_attachments == ()


def test_recognizes_pdf_metadata_and_removes_generic_file_warning() -> None:
    browser_root = Path(__file__).resolve().parents[1] / "vendor" / "playwright-browsers"
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_root)
    html = """
    <app-topic type="flow" data-topic-id="pdf-topic" data-author-name="星辰">
      <div><span class="role owner">星主</span></div>
      <span class="date">2026-07-29 12:00</span>
      <div class="talk-content-container">PDF 报告</div>
      <app-file></app-file>
    </app-topic>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            posts = KnowledgePlanetBrowser.extract_recent_owner_posts_from_page(
                page,
                group_id="group-1",
                group_name="测试星球",
                owner_id="owner-1",
                owner_name="星辰",
                api_topics=[
                    {
                        "topic_id": "pdf-topic",
                        "author": "星辰",
                        "published_at": "2026-07-29T12:00:00+08:00",
                        "files": [
                            {"file_id": "f1", "name": "报告一.pdf", "size": 12},
                            {"file_id": "f2", "name": "报告二.pdf", "size": 34},
                        ],
                    }
                ],
            )
        finally:
            browser.close()

    assert posts[0].unsupported_attachments == ()
    assert [item.name for item in posts[0].pdf_files] == ["报告一.pdf", "报告二.pdf"]
    assert posts[0].payload.source_files[0]["file_id"] == "f1"


def test_downloads_pdf_from_signed_file_url_in_order(tmp_path: Path) -> None:
    class Response:
        def __init__(self, *, payload=None, body=b"", content_type="application/json"):
            self.ok = True
            self.status = 200
            self._payload = payload
            self._body = body
            self.headers = {"content-type": content_type}

        def json(self):
            return self._payload

        def body(self):
            return self._body

    class Request:
        def __init__(self):
            self.urls = []

        def get(self, url, timeout):
            self.urls.append((url, timeout))
            if "/download_url" in url:
                file_id = url.split("/")[-2]
                return Response(
                    payload={
                        "succeeded": True,
                        "resp_data": {"download_url": f"https://files.zsxq.com/{file_id}"},
                    }
                )
            return Response(body=b"%PDF-" + url.rsplit("/", 1)[-1].encode())

    request = Request()
    files = [
        SourceFile("f1", "报告一.pdf"),
        SourceFile("f2", "报告二.pdf"),
    ]

    paths = KnowledgePlanetBrowser.download_pdf_files(request, files, tmp_path)

    assert [path.name for path in paths] == ["01-报告一.pdf", "02-报告二.pdf"]
    assert [path.read_bytes() for path in paths] == [b"%PDF-f1", b"%PDF-f2"]


def test_explains_content_protected_pdf_download_failure(tmp_path: Path) -> None:
    class Response:
        ok = True
        status = 200

        @staticmethod
        def json():
            return {
                "succeeded": False,
                "code": 1030,
                "error": "权限不足，无权该请求",
                "resp_data": {},
            }

    class Request:
        @staticmethod
        def get(_url, timeout):
            assert timeout == 30_000
            return Response()

    with pytest.raises(
        BrowserExtractionError,
        match="内容保护.*知识星球 App.*无法自动转发",
    ):
        KnowledgePlanetBrowser.download_pdf_files(
            Request(),
            [SourceFile("protected-file", "受保护报告.pdf")],
            tmp_path,
        )


def test_login_url_uses_standalone_web_login_entry() -> None:
    assert LOGIN_URL == "https://wx.zsxq.com/"


@pytest.mark.parametrize(
    "text",
    (
        "加入星球",
        "付费加入后查看全部内容",
        "立即加入 ¥399 / 年",
        "购买后查看",
        "订阅后查看",
    ),
)
def test_classifies_membership_and_paywall_pages_separately_from_login(text: str) -> None:
    assert (
        KnowledgePlanetBrowser.classify_group_access(
            "https://wx.zsxq.com/group/group-1",
            text,
        )
        == "membership"
    )


def test_classifies_login_route_as_login_required() -> None:
    assert (
        KnowledgePlanetBrowser.classify_group_access(
            "https://wx.zsxq.com/login",
            "微信扫码登录",
        )
        == "login"
    )


def test_classifies_unknown_group_page_as_unavailable_not_login() -> None:
    assert (
        KnowledgePlanetBrowser.classify_group_access(
            "https://wx.zsxq.com/group/group-1",
            "页面暂时无法加载，请稍后重试",
        )
        == "unavailable"
    )


def test_group_access_error_preserves_membership_semantics() -> None:
    class Body:
        @staticmethod
        def inner_text(timeout):
            assert timeout == 3_000
            return "当前星球需要付费加入后查看"

    class Page:
        url = "https://wx.zsxq.com/group/group-1"

        @staticmethod
        def locator(selector):
            assert selector == "body"
            return Body()

    error = KnowledgePlanetBrowser._group_access_error(Page())

    assert isinstance(error, BrowserMembershipRequired)
    assert not isinstance(error, BrowserLoginRequired)
    assert "已登录" in str(error)


def test_skill_oauth_rejects_untrusted_url(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XINGQIU_FORWARDER_DATA_DIR", str(tmp_path / "data"))
    browser = KnowledgePlanetBrowser()

    with pytest.raises(ValueError, match="不受信任"):
        browser.authorize_skill_oauth(
            "https://example.com/fake-authorization",
            lambda: None,
        )
