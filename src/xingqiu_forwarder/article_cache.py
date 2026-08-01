from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from .app_context import AppContext
from .browser import KnowledgePlanetBrowser
from .pipeline import DetectionPipeline
from .topic_reader import TopicCandidate, TopicScope


ARTICLE_CACHE_LIMIT = 20


@dataclass(frozen=True)
class OwnerPostsCache:
    posts: tuple[TopicCandidate, ...]
    observed_topic_ids: tuple[str, ...]
    checked_at: str


@dataclass(frozen=True)
class OwnerPostsResult:
    posts: tuple[TopicCandidate, ...]
    status: str
    new_count: int = 0
    had_cache: bool = False


def _post_to_dict(post: TopicCandidate) -> dict:
    return {
        "topic_id": post.topic_id,
        "scope": post.scope.__dict__,
        "published_at": post.published_at,
        "summary": post.summary,
    }


def _post_from_dict(value: dict) -> TopicCandidate:
    scope = dict(value["scope"])
    return TopicCandidate(
        str(value["topic_id"]),
        TopicScope(
            str(scope["planet_id"]), str(scope["planet_name"]),
            str(scope["owner_id"]), str(scope["owner_name"]),
        ),
        str(value.get("published_at", "")),
        str(value.get("summary", "")),
    )


def load_owner_posts_cache(
    context: AppContext,
    account_id: str,
    planet_id: str,
) -> OwnerPostsCache | None:
    value = context.storage.get_article_list_cache(account_id, planet_id)
    if value is None:
        return None
    try:
        posts = tuple(
            _post_from_dict(dict(item))
            for item in value.get("posts", [])
            if isinstance(item, dict)
        )[:ARTICLE_CACHE_LIMIT]
        observed = tuple(str(item) for item in value.get("observed_topic_ids", []))
        return OwnerPostsCache(posts, observed, str(value.get("checked_at", "")))
    except Exception:
        return None


def save_owner_posts_cache(
    context: AppContext,
    account_id: str,
    planet_id: str,
    posts: tuple[TopicCandidate, ...],
    observed_topic_ids: tuple[str, ...],
    checked_at: str,
) -> OwnerPostsCache:
    limited = posts[:ARTICLE_CACHE_LIMIT]
    context.storage.set_article_list_cache(
        account_id,
        planet_id,
        {
            "posts": [_post_to_dict(post) for post in limited],
            "observed_topic_ids": list(observed_topic_ids),
            "checked_at": checked_at,
        },
    )
    return OwnerPostsCache(limited, observed_topic_ids, checked_at)


class OwnerPostsService:
    def __init__(
        self,
        context: AppContext,
        *,
        browser_factory: Callable[[], KnowledgePlanetBrowser] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.context = context
        self.browser_factory = browser_factory or (
            lambda: KnowledgePlanetBrowser(
                self.context.paths,
                cli=self.context.zsxq,
            )
        )
        self.now = now or (lambda: datetime.now(timezone.utc))

    def load(self, *, force_full: bool = False) -> OwnerPostsResult:
        storage = self.context.storage
        account_id = str(storage.get_setting("skill_user_id", ""))
        planet_id = str(storage.get_setting("planet_id", ""))
        required = {
            "group_id": planet_id,
            "group_name": str(storage.get_setting("planet_name", "")),
            "owner_id": str(storage.get_setting("owner_id", "")),
            "owner_name": str(storage.get_setting("owner_name", "")),
        }
        if not account_id or not all(required.values()):
            raise ValueError("知识星球、账号和星主尚未配置")

        cache = load_owner_posts_cache(self.context, account_id, planet_id)
        if force_full or cache is None:
            return self._full_refresh(required, cache)
        observed = self._recent_observed(required)
        if self._is_fresh(cache.checked_at) and not observed:
            return OwnerPostsResult(cache.posts, "cached", had_cache=True)

        fetched: list[TopicCandidate] | None = None
        if not observed:
            fetched = self._fetch(required)
            observed = tuple(post.topic_id for post in fetched)
        new_ids = tuple(
            topic_id
            for topic_id in observed
            if topic_id not in cache.observed_topic_ids
        )
        checked_at = self._now_iso()
        if not new_ids:
            saved = save_owner_posts_cache(
                self.context,
                account_id,
                planet_id,
                cache.posts,
                observed,
                checked_at,
            )
            return OwnerPostsResult(saved.posts, "unchanged", had_cache=True)

        fetched = fetched or self._fetch(required)
        new_id_set = set(new_ids)
        new_posts = [
            post for post in fetched if post.topic_id in new_id_set
        ]
        merged = self._merge(new_posts, list(cache.posts))
        saved = save_owner_posts_cache(
            self.context,
            account_id,
            planet_id,
            tuple(merged),
            observed,
            checked_at,
        )
        return OwnerPostsResult(
            saved.posts,
            "updated" if new_posts else "unchanged",
            new_count=len(new_posts),
            had_cache=True,
        )

    def _full_refresh(
        self,
        required: dict[str, str],
        cache: OwnerPostsCache | None,
    ) -> OwnerPostsResult:
        fetched = self._fetch(required)
        recent = tuple(fetched[:ARTICLE_CACHE_LIMIT])
        observed = self._recent_observed(required) or tuple(
            post.topic_id for post in fetched
        )
        saved = save_owner_posts_cache(
            self.context,
            str(self.context.storage.get_setting("skill_user_id", "")),
            required["group_id"],
            recent,
            observed,
            self._now_iso(),
        )
        previous = {post.topic_id for post in cache.posts} if cache else set()
        new_count = sum(
            post.topic_id not in previous for post in saved.posts
        )
        return OwnerPostsResult(
            saved.posts,
            "full",
            new_count=new_count,
            had_cache=cache is not None,
        )

    def _fetch(self, required: dict[str, str]) -> list[TopicCandidate]:
        candidates = self.browser_factory().discover_owner_topics(**required, limit=30)
        posts = list(candidates)
        posts.sort(key=self._latest_sort_key, reverse=True)
        return posts

    def _recent_observed(self, required: dict[str, str]) -> tuple[str, ...]:
        scope = self.context.storage.get_setting("owner_topic_observed_scope", {}) or {}
        if not isinstance(scope, dict):
            return ()
        if str(scope.get("account_id", "")) != str(
            self.context.storage.get_setting("skill_user_id", "")
        ):
            return ()
        if str(scope.get("group_id", "")) != required["group_id"]:
            return ()
        if str(scope.get("owner_id", "")) != required["owner_id"]:
            return ()
        if not self._is_fresh(str(scope.get("at", ""))):
            return ()
        return tuple(str(item) for item in scope.get("topic_ids", []))

    def _is_fresh(self, value: str) -> bool:
        try:
            checked = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if checked.tzinfo is None:
                checked = checked.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return False
        interval = max(
            2,
            int(self.context.storage.get_setting("skill_interval", 2) or 2),
        )
        return self.now() - checked.astimezone(timezone.utc) <= timedelta(
            minutes=interval
        )

    def _now_iso(self) -> str:
        return self.now().astimezone(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _merge(
        new_posts: list[TopicCandidate],
        cached_posts: list[TopicCandidate],
    ) -> list[TopicCandidate]:
        unique: dict[str, TopicCandidate] = {}
        for post in (*new_posts, *cached_posts):
            unique.setdefault(post.topic_id, post)
        return sorted(
            unique.values(),
            key=OwnerPostsService._latest_sort_key,
            reverse=True,
        )[:ARTICLE_CACHE_LIMIT]

    @staticmethod
    def _latest_sort_key(post: TopicCandidate) -> tuple[int, datetime, str]:
        published = DetectionPipeline._parse_published_at(post.published_at)
        if published is None:
            return (0, datetime.min.replace(tzinfo=timezone.utc), post.published_at)
        return (1, published.astimezone(timezone.utc), post.published_at)
