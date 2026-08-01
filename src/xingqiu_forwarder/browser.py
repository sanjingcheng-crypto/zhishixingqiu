from __future__ import annotations

import os
import re
import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence, TypeVar
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from .file_names import safe_windows_filename
from .models import PostComment, PostPayload
from .paths import AppPaths, installation_root
from .topic_reader import (
    CliTopicAdapter,
    TopicCandidate,
    TopicReader,
    TopicScope,
    WebTopicAdapter,
)
from .zsxq_cli import is_skill_permission_error


GROUP_URL = "https://wx.zsxq.com/group/{group_id}"
TOPIC_URL = "https://wx.zsxq.com/group/{group_id}/topic/{topic_id}"
LOGIN_URL = "https://wx.zsxq.com/"


class BrowserLoginRequired(RuntimeError):
    pass


class BrowserExtractionError(RuntimeError):
    pass


class BrowserMembershipRequired(RuntimeError):
    pass


_LOGIN_MARKERS = re.compile(r"微信扫码登录|扫码登录|登录知识星球")
_MEMBERSHIP_MARKERS = re.compile(
    r"加入星球|付费加入|立即加入|购买后查看|开通星球|成为会员|订阅后查看|续费后查看"
)


@dataclass(frozen=True)
class WebIdentity:
    user_id: str
    name: str


@dataclass(frozen=True)
class SourceFile:
    file_id: str
    name: str
    size: int = 0

    def to_dict(self) -> dict[str, str | int]:
        return {"file_id": self.file_id, "name": self.name, "size": self.size}


@dataclass(frozen=True)
class ExtractedPost:
    payload: PostPayload
    image_urls: tuple[str, ...]
    unsupported_attachments: tuple[str, ...]
    pdf_files: tuple[SourceFile, ...] = ()


T = TypeVar("T")


class KnowledgePlanetBrowser:
    def __init__(
        self,
        paths: AppPaths | None = None,
        browser_root: Path | None = None,
        cli: Any | None = None,
    ) -> None:
        self.paths = paths or AppPaths.discover()
        self.paths.ensure()
        self.browser_root = browser_root or installation_root() / "vendor" / "playwright-browsers"
        self.cli = cli

    def configure_browser_runtime(self) -> None:
        if not self.browser_root.exists():
            raise FileNotFoundError(f"内置 Chromium 不存在：{self.browser_root}")
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(self.browser_root)

    def browser_executable(self) -> Path:
        candidates = sorted(self.browser_root.glob("chromium-*/chrome-win64/chrome.exe"))
        if not candidates:
            raise FileNotFoundError("内置 Chromium 主程序不存在")
        return candidates[-1].resolve()

    def authorize_skill_oauth(
        self,
        verification_url: str,
        finish_authorization: Callable[[], T],
        *,
        force_relogin: bool = False,
    ) -> T:
        parsed = urlparse(verification_url)
        if parsed.scheme != "https" or parsed.hostname not in {
            "garden.zsxq.com",
            "wx.zsxq.com",
        }:
            raise ValueError("知识星球 Skill 返回了不受信任的授权地址")
        self.configure_browser_runtime()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(self.paths.browser_profile),
                executable_path=str(self.browser_executable()),
                headless=False,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                if force_relogin:
                    context.clear_cookies()
                    for origin in ("https://wx.zsxq.com", "https://garden.zsxq.com"):
                        cdp = context.new_cdp_session(page)
                        cdp.send(
                            "Storage.clearDataForOrigin",
                            {"origin": origin, "storageTypes": "all"},
                        )
                page.goto(verification_url, wait_until="domcontentloaded")
                return finish_authorization()
            finally:
                context.close()

    def login_interactive(
        self,
        group_id: str,
        timeout_ms: int = 600_000,
        *,
        force_relogin: bool = False,
    ) -> WebIdentity:
        self.configure_browser_runtime()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(self.paths.browser_profile),
                executable_path=str(self.browser_executable()),
                headless=False,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                group_url = GROUP_URL.format(group_id=group_id)
                if force_relogin:
                    page.goto(LOGIN_URL, wait_until="domcontentloaded")
                    context.clear_cookies()
                    cdp = context.new_cdp_session(page)
                    cdp.send(
                        "Storage.clearDataForOrigin",
                        {
                            "origin": "https://wx.zsxq.com",
                            "storageTypes": "all",
                        },
                    )
                    page.evaluate("() => sessionStorage.clear()")
                    page.goto(LOGIN_URL, wait_until="domcontentloaded")
                else:
                    page.goto(group_url, wait_until="domcontentloaded")
                if "/login" in page.url:
                    if not force_relogin:
                        page.goto(LOGIN_URL, wait_until="domcontentloaded")
                    try:
                        page.wait_for_function(
                            "() => !location.pathname.startsWith('/login')",
                            timeout=timeout_ms,
                        )
                    except Exception as error:
                        raise BrowserLoginRequired("知识星球网页登录尚未完成") from error
                    page.goto(group_url, wait_until="domcontentloaded")
                try:
                    page.locator("app-topic").first.wait_for(state="attached", timeout=30_000)
                except Exception as error:
                    raise self._group_access_error(page) from error
                return self.read_web_identity(page)
            finally:
                context.close()

    def check_login(self, group_id: str) -> WebIdentity:
        self.configure_browser_runtime()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(self.paths.browser_profile),
                executable_path=str(self.browser_executable()),
                headless=True,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(GROUP_URL.format(group_id=group_id), wait_until="domcontentloaded")
                try:
                    page.locator("app-topic").first.wait_for(state="attached", timeout=15_000)
                except Exception as error:
                    raise self._group_access_error(page) from error
                return self.read_web_identity(page)
            finally:
                context.close()

    def fetch_owner_posts(
        self,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int = 30,
    ) -> list[ExtractedPost]:
        if self.cli is not None:
            try:
                topics = self.cli.owner_topics(group_id, owner_id, limit=limit)
            except Exception as error:
                if not is_skill_permission_error(error):
                    raise
                return self._fetch_owner_posts_from_web(
                    group_id=group_id,
                    group_name=group_name,
                    owner_id=owner_id,
                    owner_name=owner_name,
                    limit=limit,
                )
            return self.extract_recent_owner_posts_from_cli(
                topics,
                group_id=group_id,
                group_name=group_name,
                owner_id=owner_id,
                owner_name=owner_name,
                limit=limit,
            )
        return self._fetch_owner_posts_from_web(
            group_id=group_id,
            group_name=group_name,
            owner_id=owner_id,
            owner_name=owner_name,
            limit=limit,
        )

    def discover_owner_topics(
        self,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int = 30,
    ) -> tuple[TopicCandidate, ...]:
        scope = TopicScope(group_id, group_name, owner_id, owner_name)
        cli_adapter = None if self.cli is None else CliTopicAdapter(self.cli)
        reader = TopicReader(
            cli=cli_adapter,
            web=WebTopicAdapter(self._fetch_owner_posts_from_web),
        )
        return reader.discover(scope, limit=limit)

    def fetch_owner_topic_ids(
        self,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int = 30,
    ) -> list[str]:
        """Read an owner's topic ids, falling back to the signed-in web session."""
        if self.cli is not None:
            try:
                values = self.cli.owner_topic_ids(group_id, owner_id)
                return list(dict.fromkeys(str(value) for value in values if str(value)))
            except Exception as error:
                if not is_skill_permission_error(error):
                    raise
        posts = self._fetch_owner_posts_from_web(
            group_id=group_id,
            group_name=group_name,
            owner_id=owner_id,
            owner_name=owner_name,
            limit=limit,
        )
        return list(
            dict.fromkeys(
                str(post.payload.topic_id)
                for post in posts
                if str(post.payload.topic_id)
            )
        )

    def _fetch_owner_posts_from_web(
        self,
        *,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int,
    ) -> list[ExtractedPost]:
        self.configure_browser_runtime()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(self.paths.browser_profile),
                executable_path=str(self.browser_executable()),
                headless=True,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                api_topics: list[dict[str, Any]] = []

                def capture_topics(response) -> None:
                    if f"/groups/{group_id}/topics" not in response.url:
                        return
                    try:
                        captured = self._topic_metadata_from_api(response.json())
                    except Exception:
                        return
                    if len(captured) > len(api_topics):
                        api_topics[:] = captured

                page.on("response", capture_topics)
                page.goto(GROUP_URL.format(group_id=group_id), wait_until="domcontentloaded")
                try:
                    page.locator("app-topic").first.wait_for(state="attached", timeout=20_000)
                except Exception as error:
                    raise self._group_access_error(page) from error
                return self.extract_recent_owner_posts_from_page(
                    page,
                    group_id=group_id,
                    group_name=group_name,
                    owner_id=owner_id,
                    owner_name=owner_name,
                    limit=limit,
                    api_topics=api_topics,
                )
            finally:
                context.close()

    @staticmethod
    def extract_recent_owner_posts_from_cli(
        topics: Sequence[dict[str, Any]],
        *,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int = 30,
    ) -> list[ExtractedPost]:
        """Convert official CLI topic summaries without depending on webpage DOM."""
        results: list[ExtractedPost] = []
        for item in topics:
            if not isinstance(item, dict):
                continue
            owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
            item_owner_id = str(owner.get("user_id") or owner.get("id") or "")
            if item_owner_id and item_owner_id != str(owner_id):
                continue
            if str(item.get("type") or "talk").casefold() not in {"talk", "flow"}:
                continue
            topic_id = str(item.get("topic_id") or item.get("id") or "")
            if not topic_id:
                continue
            title = str(item.get("title") or "").strip()
            content = str(item.get("content") or item.get("text") or "").strip()
            text = content or title
            if title and content and title != content and not content.startswith(title):
                text = f"{title}\n\n{content}"
            image_urls = tuple(
                value
                for value in (
                    KnowledgePlanetBrowser._cli_image_url(image)
                    for image in (item.get("images") or [])
                )
                if value
            )
            source_files: list[SourceFile] = []
            for value in item.get("files") or []:
                if not isinstance(value, dict):
                    continue
                file_id = str(value.get("file_id") or value.get("id") or "")
                raw_name = str(value.get("name") or value.get("file_name") or "")
                if file_id and raw_name:
                    source_files.append(
                        SourceFile(
                            file_id,
                            safe_windows_filename(raw_name),
                            int(value.get("size") or 0),
                        )
                    )
            pdf_files = tuple(
                value
                for value in source_files
                if Path(value.name).suffix.casefold() == ".pdf"
            )
            unsupported = () if len(pdf_files) == len(source_files) else ("file",)
            links = [
                {"url": match.group(0), "text": match.group(0)}
                for match in re.finditer(r"https?://[^\s]+", text)
            ]
            payload = PostPayload(
                topic_id=topic_id,
                planet_id=group_id,
                planet_name=group_name,
                owner_id=owner_id,
                owner_name=owner_name,
                published_at=str(item.get("create_time") or item.get("created_at") or ""),
                text=text,
                source_url=TOPIC_URL.format(group_id=group_id, topic_id=topic_id),
                source_images=list(image_urls),
                source_files=[value.to_dict() for value in source_files],
                links=links,
            )
            results.append(ExtractedPost(payload, image_urls, unsupported, pdf_files))
            if len(results) >= limit:
                break
        return results

    @staticmethod
    def _cli_image_url(value: Any) -> str:
        if isinstance(value, str):
            return value.strip()
        if not isinstance(value, dict):
            return ""
        for key in ("original", "large", "url", "image_url", "thumbnail"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
            if isinstance(candidate, dict):
                nested = str(candidate.get("url") or candidate.get("image_url") or "").strip()
                if nested:
                    return nested
        return ""

    def fetch_post_snapshot(self, post: ExtractedPost) -> ExtractedPost:
        """Fetch the article again at send time and include the complete visible comment tree."""
        if self.cli is not None:
            try:
                return self._fetch_post_snapshot_from_cli(post)
            except Exception as error:
                if not is_skill_permission_error(error):
                    raise
                return self._fetch_post_snapshot_from_web(post)
        return self._fetch_post_snapshot_from_web(post)

    def _fetch_post_snapshot_from_web(self, post: ExtractedPost) -> ExtractedPost:
        self.configure_browser_runtime()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(self.paths.browser_profile),
                executable_path=str(self.browser_executable()),
                headless=True,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(post.payload.source_url, wait_until="domcontentloaded")
                try:
                    page.locator("app-topic").first.wait_for(state="attached", timeout=20_000)
                except Exception as error:
                    try:
                        visible_text = page.locator("body").inner_text(timeout=3_000)
                    except Exception:
                        visible_text = ""
                    if not self._looks_like_topic_detail_page(
                        page.url,
                        visible_text,
                        post,
                    ):
                        raise self._group_access_error(page) from error
                self._expand_all_comments(page)
                return self.extract_post_snapshot_from_html(page.content(), post)
            finally:
                context.close()

    def _fetch_post_snapshot_from_cli(self, fallback: ExtractedPost) -> ExtractedPost:
        topic = self.cli.topic_info(fallback.payload.topic_id)
        topic.setdefault("topic_id", fallback.payload.topic_id)
        topic.setdefault(
            "owner",
            {
                "user_id": fallback.payload.owner_id,
                "name": fallback.payload.owner_name,
            },
        )
        if not (topic.get("content") or topic.get("text") or topic.get("title")):
            topic["content"] = fallback.payload.text
        converted = self.extract_recent_owner_posts_from_cli(
            [topic],
            group_id=fallback.payload.planet_id,
            group_name=fallback.payload.planet_name,
            owner_id=fallback.payload.owner_id,
            owner_name=fallback.payload.owner_name,
            limit=1,
        )
        if not converted:
            raise BrowserExtractionError("知识星球主题详情无法识别")
        latest = converted[0]
        comments = self._comments_from_cli(
            self.cli.topic_comments(fallback.payload.topic_id)
        )
        comment_images = [
            url
            for comment in comments
            for url in comment.image_urls
        ]
        all_images = list(dict.fromkeys((*latest.image_urls, *comment_images)))
        payload = replace(
            latest.payload,
            source_images=all_images,
            comments=comments,
        )
        return ExtractedPost(
            payload=payload,
            image_urls=tuple(all_images),
            unsupported_attachments=latest.unsupported_attachments,
            pdf_files=latest.pdf_files,
        )

    @staticmethod
    def _looks_like_topic_detail_page(
        url: str,
        visible_text: str,
        fallback: ExtractedPost,
    ) -> bool:
        if "/topic/" not in urlparse(url).path.casefold():
            return False
        if KnowledgePlanetBrowser.classify_group_access(url, visible_text) in {
            "login",
            "membership",
        }:
            return False
        body = visible_text.strip()
        if not body:
            return False
        candidates = [
            line.strip()
            for line in fallback.payload.text.splitlines()
            if len(line.strip()) >= 6
        ]
        return any(candidate in body for candidate in candidates[:3])

    @staticmethod
    def _comments_from_cli(values: Sequence[dict[str, Any]]) -> list[PostComment]:
        comments: list[PostComment] = []
        seen: set[str] = set()

        def append_comment(item: dict[str, Any], depth: int) -> None:
            text = str(item.get("text") or item.get("content") or "").strip()
            identifier = str(item.get("comment_id") or item.get("id") or "")
            identity = identifier or hashlib.sha256(
                f"{depth}:{text}".encode("utf-8")
            ).hexdigest()
            if identity in seen:
                return
            seen.add(identity)
            author = KnowledgePlanetBrowser._cli_person(item)
            replied = item.get("replied_comment")
            if not isinstance(replied, dict):
                replied = item.get("reply_to_comment")
            replied = replied if isinstance(replied, dict) else {}
            replied_author = KnowledgePlanetBrowser._cli_person(replied)
            reply_to = str(item.get("reply_to") or replied_author.get("name") or "")
            quote = str(replied.get("text") or replied.get("content") or "").strip()
            image_urls = tuple(
                value
                for value in (
                    KnowledgePlanetBrowser._cli_image_url(image)
                    for image in (item.get("images") or [])
                )
                if value
            )
            attachments: list[dict[str, str]] = []
            for value in item.get("files") or []:
                if not isinstance(value, dict):
                    continue
                name = str(value.get("name") or value.get("file_name") or "")
                kind = str(value.get("type") or Path(name).suffix.lstrip(".") or "file")
                attachments.append({"name": name, "type": kind})
            if text or identifier:
                comments.append(
                    PostComment(
                        comment_id=identifier or f"comment-{len(comments) + 1}",
                        author_name=str(author.get("name") or "匿名用户"),
                        published_at=str(
                            item.get("create_time") or item.get("created_at") or ""
                        ),
                        text=text,
                        depth=max(0, depth),
                        reply_to=reply_to,
                        quote=quote,
                        image_urls=image_urls,
                        attachments=tuple(attachments),
                    )
                )
            for key in ("replies", "children", "comments"):
                children = item.get(key)
                if isinstance(children, list):
                    for child in children:
                        if isinstance(child, dict):
                            append_comment(child, depth + 1)

        for value in values:
            if isinstance(value, dict):
                append_comment(value, 0)
        return comments

    @staticmethod
    def _cli_person(value: dict[str, Any]) -> dict[str, Any]:
        for key in ("owner", "user", "author"):
            candidate = value.get(key)
            if isinstance(candidate, dict):
                return candidate
        return {}

    @staticmethod
    def _expand_all_comments(page, max_rounds: int = 40) -> None:
        stable_rounds = 0
        previous_signature: tuple[int, int] | None = None
        for _round in range(max_rounds):
            clicked = int(
                page.evaluate(
                    """
                    () => {
                      const pattern = /(展开更多|更多回复|查看全部|加载更多|全部评论|条回复)/;
                      const nodes = [...document.querySelectorAll('button, a, [role="button"]')];
                      let clicked = 0;
                      for (const node of nodes) {
                        const text = (node.innerText || node.textContent || '').trim();
                        const style = getComputedStyle(node);
                        if (pattern.test(text) && style.display !== 'none' && style.visibility !== 'hidden') {
                          node.click();
                          clicked += 1;
                        }
                      }
                      window.scrollTo(0, document.body.scrollHeight);
                      return clicked;
                    }
                    """
                )
            )
            page.wait_for_timeout(250)
            signature = tuple(
                page.evaluate(
                    """
                    () => [
                      document.querySelectorAll('app-comment, [data-comment-id], .comment-item, .reply-item').length,
                      document.body.scrollHeight
                    ]
                    """
                )
            )
            if clicked == 0 and signature == previous_signature:
                stable_rounds += 1
                if stable_rounds >= 2:
                    return
            else:
                stable_rounds = 0
            previous_signature = signature
        raise BrowserExtractionError("评论未能完整展开，请稍后重试")

    @staticmethod
    def extract_post_snapshot_from_html(
        html: str,
        fallback: ExtractedPost,
    ) -> ExtractedPost:
        soup = BeautifulSoup(html, "html.parser")
        topic = soup.select_one("app-topic") or soup
        content = topic.select_one(".talk-content-container")
        body = content.get_text("\n", strip=True) if content else fallback.payload.text
        comments: list[PostComment] = []
        comment_images: list[str] = []
        seen: set[str] = set()
        selectors = (
            "app-comment, [data-comment-id], .comment-item, .comment-container, "
            ".reply-item, [class*='comment-item'], [class*='reply-item']"
        )
        for index, node in enumerate(topic.select(selectors)):
            if not isinstance(node, Tag):
                continue
            identifier = str(
                node.get("data-comment-id")
                or node.get("data-id")
                or node.get("id")
                or ""
            )
            text_node = KnowledgePlanetBrowser._first_node(
                node,
                (
                    ".comment-content",
                    ".reply-content",
                    ".content",
                    ".text",
                    "[class*='comment-content']",
                    "[class*='reply-content']",
                ),
            )
            text = (text_node or node).get_text(" ", strip=True)
            if not text:
                continue
            identity = identifier or hashlib.sha256(text.encode("utf-8")).hexdigest()
            if identity in seen:
                continue
            seen.add(identity)
            author_node = KnowledgePlanetBrowser._first_node(
                node,
                (".author", ".user-name", ".nickname", "[class*='author']"),
            )
            time_node = KnowledgePlanetBrowser._first_node(
                node,
                ("time", ".date", ".time", "[class*='time']"),
            )
            quote_node = KnowledgePlanetBrowser._first_node(
                node,
                (".quote", ".reference", "[class*='quote']"),
            )
            class_text = " ".join(str(item) for item in node.get("class", []))
            depth = 1 if "reply" in class_text.casefold() else 0
            parent = node.parent
            while isinstance(parent, Tag):
                parent_classes = " ".join(str(item) for item in parent.get("class", []))
                if parent.name == "app-comment" or "comment-item" in parent_classes:
                    depth = max(depth, 1)
                    break
                parent = parent.parent
            image_urls: list[str] = []
            for image in node.select("img[src]"):
                classes = " ".join(str(item) for item in image.get("class", []))
                alt = str(image.get("alt", ""))
                if re.search(r"avatar|头像|emoji", f"{classes} {alt}", re.I):
                    continue
                url = str(image.get("src") or "").strip()
                if url and url not in image_urls:
                    image_urls.append(url)
                    comment_images.append(url)
            attachments: list[dict[str, str]] = []
            for link in node.select("a[href]"):
                label = link.get_text(" ", strip=True)
                href = str(link.get("href") or "")
                extension = Path(urlparse(href).path).suffix.casefold()
                if extension in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".mp3", ".mp4"}:
                    attachments.append(
                        {"name": label or Path(urlparse(href).path).name, "type": extension.lstrip(".")}
                    )
            reply_match = re.match(r"回复\s*([^:：\s]+)", text)
            comments.append(
                PostComment(
                    comment_id=identifier or f"comment-{index + 1}",
                    author_name=(author_node.get_text(" ", strip=True) if author_node else "匿名用户"),
                    published_at=(
                        str(time_node.get("datetime") or time_node.get_text(" ", strip=True))
                        if time_node
                        else ""
                    ),
                    text=text,
                    depth=depth,
                    reply_to=reply_match.group(1) if reply_match else "",
                    quote=quote_node.get_text(" ", strip=True) if quote_node else "",
                    image_urls=tuple(image_urls),
                    attachments=tuple(attachments),
                )
            )
        all_images = list(dict.fromkeys((*fallback.image_urls, *comment_images)))
        payload = replace(
            fallback.payload,
            text=body,
            source_images=all_images,
            comments=comments,
        )
        return ExtractedPost(
            payload=payload,
            image_urls=tuple(all_images),
            unsupported_attachments=fallback.unsupported_attachments,
            pdf_files=fallback.pdf_files,
        )

    @staticmethod
    def _first_node(node: Tag, selectors: Sequence[str]) -> Tag | None:
        for selector in selectors:
            candidate = node.select_one(selector)
            if isinstance(candidate, Tag):
                return candidate
        return None

    def download_posts_images(
        self,
        posts: Iterable[ExtractedPost],
        destination_root: Path,
    ) -> dict[str, list[Path]]:
        posts = list(posts)
        if not any(post.image_urls for post in posts):
            return {post.payload.topic_id: [] for post in posts}
        self.configure_browser_runtime()
        from playwright.sync_api import sync_playwright

        results: dict[str, list[Path]] = {}
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(self.paths.browser_profile),
                executable_path=str(self.browser_executable()),
                headless=True,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            try:
                for post in posts:
                    results[post.payload.topic_id] = self.download_original_images(
                        context.request,
                        post.image_urls,
                        destination_root / post.payload.topic_id,
                    )
            finally:
                context.close()
        return results

    def download_posts_pdfs(
        self,
        posts: Iterable[ExtractedPost],
        destination_root: Path,
    ) -> dict[str, list[Path]]:
        posts = list(posts)
        if not any(post.pdf_files for post in posts):
            return {post.payload.topic_id: [] for post in posts}
        self.configure_browser_runtime()
        from playwright.sync_api import sync_playwright

        results: dict[str, list[Path]] = {}
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(self.paths.browser_profile),
                executable_path=str(self.browser_executable()),
                headless=True,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            try:
                for post in posts:
                    destination = destination_root / post.payload.topic_id
                    results[post.payload.topic_id] = self.download_pdf_files(
                        context.request,
                        post.pdf_files,
                        destination,
                    )
            finally:
                context.close()
        return results

    @staticmethod
    def classify_group_access(url: str, visible_text: str) -> str:
        path = urlparse(url).path.casefold()
        text = visible_text.strip()
        if path.startswith("/login") or _LOGIN_MARKERS.search(text):
            return "login"
        if _MEMBERSHIP_MARKERS.search(text):
            return "membership"
        return "unavailable"

    @staticmethod
    def _group_access_error(page) -> RuntimeError:
        try:
            visible_text = page.locator("body").inner_text(timeout=3_000)
        except Exception:
            visible_text = ""
        state = KnowledgePlanetBrowser.classify_group_access(page.url, visible_text)
        if state == "login":
            return BrowserLoginRequired("知识星球网页登录已失效")
        if state == "membership":
            return BrowserMembershipRequired(
                "当前网页登录账号已登录，但未加入或无权访问所选知识星球；"
                "如果页面显示付费加入，请切换到已购买该星球的账号"
            )
        return BrowserExtractionError(
            "知识星球页面已打开，但未识别到主题流；可能是页面结构变化或暂时不可用"
        )

    @staticmethod
    def read_web_identity(page) -> WebIdentity:
        selectors = (
            "a[href*='/user/'][data-user-id]",
            "[data-current-user-id]",
            ".current-user a[href*='/user/']",
            ".user-menu a[href*='/user/']",
        )
        for selector in selectors:
            locator = page.locator(selector).first
            if not locator.count():
                continue
            user_id = locator.get_attribute("data-user-id") or locator.get_attribute("data-current-user-id")
            href = locator.get_attribute("href") or ""
            if not user_id:
                match = re.search(r"/user/(\d+)", href)
                user_id = match.group(1) if match else ""
            name = (locator.get_attribute("data-user-name") or locator.inner_text()).strip().splitlines()[0]
            if user_id:
                return WebIdentity(str(user_id), name)
        try:
            value = page.evaluate(
                """
                async () => {
                  const paths = ['/v3/users/self', '/v2/users/self'];
                  const findUser = (value) => {
                    if (!value || typeof value !== 'object') return null;
                    const id = value.user_id || value.userId;
                    const name = value.name || value.alias || value.nickname || value.user_name;
                    if (id && name) return {user_id: String(id), name: String(name)};
                    for (const child of Object.values(value)) {
                      const found = findUser(child);
                      if (found) return found;
                    }
                    return null;
                  };
                  for (const path of paths) {
                    try {
                      const response = await fetch(path, {credentials: 'include'});
                      if (!response.ok) continue;
                      const found = findUser(await response.json());
                      if (found) return found;
                    } catch (_) {}
                  }
                  return null;
                }
                """
            )
            if value:
                return WebIdentity(str(value["user_id"]), str(value["name"]))
        except Exception:
            pass
        return WebIdentity("", "")

    @staticmethod
    def extract_recent_owner_posts_from_page(
        page,
        group_id: str,
        group_name: str,
        owner_id: str,
        owner_name: str,
        limit: int = 30,
        api_topics: Sequence[dict[str, str]] = (),
    ) -> list[ExtractedPost]:
        topics = page.locator("app-topic")
        results: list[ExtractedPost] = []
        for index in range(min(topics.count(), limit)):
            topic = topics.nth(index)
            if not topic.locator(".role.owner").count():
                continue
            topic_type = (
                topic.get_attribute("type")
                or topic.get_attribute("data-type")
                or str(topic.evaluate("element => element.type || ''"))
            ).strip().lower()
            if topic_type != "flow":
                continue
            author = KnowledgePlanetBrowser._topic_author(topic, owner_name)
            if author != owner_name:
                continue
            content = topic.locator(".talk-content-container").first
            if not content.count():
                continue
            text = content.inner_text().strip()
            date = topic.locator(".date").first
            if not date.count():
                continue
            published_at = (
                date.get_attribute("datetime")
                or date.get_attribute("title")
                or date.get_attribute("data-time")
                or date.inner_text()
            ).strip()
            topic_id = KnowledgePlanetBrowser._topic_id(topic)
            if not topic_id:
                topic_id = KnowledgePlanetBrowser._topic_id_from_metadata(
                    api_topics,
                    index=index,
                    author=author,
                    published_at=published_at,
                )
            if not topic_id:
                continue
            image_urls = KnowledgePlanetBrowser._topic_images(topic)
            source_files = KnowledgePlanetBrowser._topic_files_from_metadata(
                api_topics,
                topic_id,
            )
            pdf_files = tuple(
                source_file
                for source_file in source_files
                if Path(source_file.name).suffix.casefold() == ".pdf"
            )
            unsupported = KnowledgePlanetBrowser._unsupported_attachments(topic)
            if (
                "file" in unsupported
                and source_files
                and len(pdf_files) == len(source_files)
            ):
                unsupported.remove("file")
            links = KnowledgePlanetBrowser._topic_links(content)
            payload = PostPayload(
                topic_id=topic_id,
                planet_id=group_id,
                planet_name=group_name,
                owner_id=owner_id,
                owner_name=owner_name,
                published_at=published_at,
                text=text,
                source_url=TOPIC_URL.format(group_id=group_id, topic_id=topic_id),
                source_images=list(image_urls),
                source_files=[source_file.to_dict() for source_file in source_files],
                links=links,
            )
            results.append(
                ExtractedPost(
                    payload,
                    tuple(image_urls),
                    tuple(unsupported),
                    pdf_files,
                )
            )
        return results

    @staticmethod
    def _topic_metadata_from_api(payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            return []
        value = payload.get("resp_data", payload.get("data", payload))
        topics = value.get("topics", []) if isinstance(value, dict) else []
        results: list[dict[str, Any]] = []
        for topic in topics if isinstance(topics, list) else []:
            if not isinstance(topic, dict):
                continue
            content = topic.get("talk") if isinstance(topic.get("talk"), dict) else {}
            owner = content.get("owner") if isinstance(content.get("owner"), dict) else {}
            topic_id = str(topic.get("topic_id") or topic.get("id") or "")
            if not topic_id:
                continue
            results.append(
                {
                    "topic_id": topic_id,
                    "author": str(owner.get("name") or owner.get("alias") or ""),
                    "published_at": str(topic.get("create_time") or topic.get("created_at") or ""),
                    "files": [
                        {
                            "file_id": str(item.get("file_id") or item.get("id") or ""),
                            "name": str(item.get("name") or item.get("file_name") or ""),
                            "size": int(item.get("size") or 0),
                        }
                        for item in (content.get("files") or [])
                        if isinstance(item, dict)
                    ],
                }
            )
        return results

    @staticmethod
    def _topic_id_from_metadata(
        metadata: Sequence[dict[str, Any]],
        *,
        index: int,
        author: str,
        published_at: str,
    ) -> str:
        normalized_time = KnowledgePlanetBrowser._normalized_minute(published_at)
        for item in metadata:
            if item.get("author") != author:
                continue
            if KnowledgePlanetBrowser._normalized_minute(item.get("published_at", "")) == normalized_time:
                return str(item.get("topic_id") or "")
        if 0 <= index < len(metadata):
            candidate = metadata[index]
            if candidate.get("author") == author:
                return str(candidate.get("topic_id") or "")
        return ""

    @staticmethod
    def _topic_files_from_metadata(
        metadata: Sequence[dict[str, Any]],
        topic_id: str,
    ) -> list[SourceFile]:
        item = next(
            (value for value in metadata if str(value.get("topic_id") or "") == topic_id),
            None,
        )
        if item is None:
            return []
        results: list[SourceFile] = []
        for value in (item.get("files") or []):
            if not isinstance(value, dict):
                continue
            file_id = str(value.get("file_id") or "")
            raw_name = str(value.get("name") or "")
            name = safe_windows_filename(raw_name) if raw_name else ""
            if file_id and name:
                results.append(SourceFile(file_id, name, int(value.get("size") or 0)))
        return results

    @staticmethod
    def _normalized_minute(value: str) -> str:
        return "".join(re.findall(r"\d+", value))[:12]

    @staticmethod
    def _topic_author(topic, expected_owner: str) -> str:
        attribute = topic.get_attribute("data-author-name")
        if attribute:
            return attribute.strip().splitlines()[0]
        selectors = (
            ".topic-author .name",
            ".user-name",
            ".nickname",
            ".author-name",
            ".owner-name",
        )
        for selector in selectors:
            locator = topic.locator(selector).first
            if locator.count():
                return locator.inner_text().strip().splitlines()[0]
        badge = topic.locator(".role.owner").first
        if badge.count():
            parent_text = badge.locator("xpath=..").inner_text().strip().splitlines()
            if expected_owner in (line.strip() for line in parent_text):
                return expected_owner
        return ""

    @staticmethod
    def _topic_id(topic) -> str:
        for attribute in ("data-topic-id", "topic-id", "data-id", "id"):
            value = topic.get_attribute(attribute)
            if value:
                match = re.search(r"([A-Za-z0-9_-]{4,})$", value)
                if match:
                    return match.group(1)
        links = topic.locator("a[href*='/topic/']")
        for index in range(links.count()):
            href = links.nth(index).get_attribute("href") or ""
            match = re.search(r"/topic/([A-Za-z0-9_-]+)", href)
            if match:
                return match.group(1)
        return ""

    @staticmethod
    def _topic_images(topic) -> list[str]:
        images = topic.locator(
            ".talk-content-container img, .images img, .image-container img, app-image img"
        )
        urls: list[str] = []
        for index in range(images.count()):
            image = images.nth(index)
            url = ""
            for attribute in ("data-original", "data-origin", "data-src", "src"):
                url = image.get_attribute(attribute) or ""
                if url:
                    break
            if not url or url.startswith("data:") or url in urls:
                continue
            urls.append(url)
        return urls

    @staticmethod
    def _unsupported_attachments(topic) -> list[str]:
        selectors = {
            "video": "video, app-video, .video-container",
            "audio": "audio, app-audio, .audio-container",
            "file": "app-file, .file-container, .attachment-file",
            "poll": "app-poll, .poll-container, .vote-container",
        }
        return [name for name, selector in selectors.items() if topic.locator(selector).count()]

    @staticmethod
    def _topic_links(content) -> list[dict[str, str]]:
        links: list[dict[str, str]] = []
        anchors = content.locator("a[href]")
        for index in range(anchors.count()):
            anchor = anchors.nth(index)
            href = anchor.get_attribute("href") or ""
            if not href.startswith(("http://", "https://")):
                continue
            links.append({"title": anchor.inner_text().strip(), "url": href})
        return links

    @staticmethod
    def download_original_images(request_context, image_urls: Iterable[str], destination: Path) -> list[Path]:
        destination.mkdir(parents=True, exist_ok=True)
        downloaded: list[Path] = []
        for index, url in enumerate(image_urls):
            response = request_context.get(url, timeout=30_000)
            if not response.ok:
                raise BrowserExtractionError(f"原图下载失败：HTTP {response.status}")
            content_type = (response.headers.get("content-type") or "").split(";", 1)[0].lower()
            if not content_type.startswith("image/"):
                raise BrowserExtractionError("原图响应不是图片")
            extension = KnowledgePlanetBrowser._image_extension(url, content_type)
            path = destination / f"original-{index + 1:02d}{extension}"
            temporary = path.with_suffix(path.suffix + ".part")
            temporary.write_bytes(response.body())
            os.replace(temporary, path)
            downloaded.append(path.resolve())
        return downloaded

    @staticmethod
    def download_pdf_files(
        request_context,
        source_files: Iterable[SourceFile],
        destination: Path,
    ) -> list[Path]:
        destination.mkdir(parents=True, exist_ok=True)
        downloaded: list[Path] = []
        for index, source_file in enumerate(source_files):
            if Path(source_file.name).suffix.casefold() != ".pdf":
                raise BrowserExtractionError(f"附件不是 PDF：{source_file.name}")
            metadata = request_context.get(
                f"https://api.zsxq.com/v2/files/{source_file.file_id}/download_url",
                timeout=30_000,
            )
            if not metadata.ok:
                raise BrowserExtractionError(
                    f"PDF 下载地址获取失败：HTTP {metadata.status}"
                )
            payload = metadata.json()
            download_url = str(
                (payload.get("resp_data") or {}).get("download_url") or ""
            )
            if not payload.get("succeeded") or not download_url:
                code = str(payload.get("code") or "")
                error = str(payload.get("error") or payload.get("info") or "").strip()
                if code == "1030" or "权限" in error:
                    raise BrowserExtractionError(
                        "此 PDF 受知识星球访问权限或内容保护限制，仅支持在知识星球 App 内查看，无法自动转发"
                    )
                detail = f"（错误码 {code}）" if code else ""
                raise BrowserExtractionError(
                    f"知识星球未提供 PDF 下载地址{detail}"
                )
            response = request_context.get(download_url, timeout=60_000)
            if not response.ok:
                raise BrowserExtractionError(f"PDF 下载失败：HTTP {response.status}")
            body = response.body()
            if not body.startswith(b"%PDF-"):
                raise BrowserExtractionError("下载的附件不是有效 PDF")
            safe_name = safe_windows_filename(source_file.name)
            path = destination / f"{index + 1:02d}-{safe_name}"
            temporary = path.with_suffix(path.suffix + ".part")
            temporary.write_bytes(body)
            os.replace(temporary, path)
            downloaded.append(path.resolve())
        return downloaded

    @staticmethod
    def _image_extension(url: str, content_type: str) -> str:
        mapping = {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/gif": ".gif",
        }
        if content_type in mapping:
            return mapping[content_type]
        suffix = Path(urlparse(url).path).suffix.lower()
        return suffix if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"} else ".img"
