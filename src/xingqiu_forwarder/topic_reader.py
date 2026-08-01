from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .models import PostPayload
from .zsxq_cli import is_skill_permission_error


@dataclass(frozen=True)
class TopicScope:
    planet_id: str
    planet_name: str
    owner_id: str
    owner_name: str


@dataclass(frozen=True)
class TopicCandidate:
    """A list result used only to discover a topic that may need a snapshot."""

    topic_id: str
    scope: TopicScope
    published_at: str
    summary: str


@dataclass(frozen=True)
class TopicFile:
    file_id: str
    name: str
    size: int = 0

    def to_dict(self) -> dict[str, str | int]:
        return {"file_id": self.file_id, "name": self.name, "size": self.size}


@dataclass(frozen=True)
class TopicSnapshot:
    payload: PostPayload
    image_urls: tuple[str, ...]
    unsupported_attachments: tuple[str, ...]
    pdf_files: tuple[TopicFile, ...] = ()


class TopicAdapter(Protocol):
    def discover(self, scope: TopicScope, *, limit: int) -> tuple[TopicCandidate, ...]: ...

    def read_snapshot(self, candidate: TopicCandidate) -> TopicSnapshot: ...


class CliTopicAdapter:
    def __init__(
        self,
        cli: Any,
        read_snapshot: Callable[[TopicCandidate], TopicSnapshot] | None = None,
    ) -> None:
        self._cli = cli
        self._read_snapshot = read_snapshot

    def discover(self, scope: TopicScope, *, limit: int) -> tuple[TopicCandidate, ...]:
        values = self._cli.owner_topics(scope.planet_id, scope.owner_id, limit=limit)
        candidates: list[TopicCandidate] = []
        for value in values:
            owner = value.get("owner") if isinstance(value.get("owner"), dict) else {}
            owner_id = str(owner.get("user_id") or owner.get("id") or "")
            if owner_id and owner_id != scope.owner_id:
                continue
            topic_id = str(value.get("topic_id") or value.get("id") or "")
            if not topic_id:
                continue
            title = str(value.get("title") or "").strip()
            content = str(value.get("content") or value.get("text") or "").strip()
            summary = content or title
            if title and content and title != content and not content.startswith(title):
                summary = f"{title}\n\n{content}"
            candidates.append(
                TopicCandidate(
                    topic_id,
                    scope,
                    str(value.get("create_time") or value.get("created_at") or ""),
                    summary,
                )
            )
            if len(candidates) >= limit:
                break
        return tuple(candidates)

    def read_snapshot(self, candidate: TopicCandidate) -> TopicSnapshot:
        if self._read_snapshot is None:
            raise NotImplementedError("CLI snapshot reader is not configured")
        return self._read_snapshot(candidate)


class WebTopicAdapter:
    def __init__(
        self,
        fetch_owner_posts: Callable[..., list[Any]],
        read_snapshot: Callable[[TopicCandidate], TopicSnapshot] | None = None,
    ) -> None:
        self._fetch_owner_posts = fetch_owner_posts
        self._read_snapshot = read_snapshot

    def discover(self, scope: TopicScope, *, limit: int) -> tuple[TopicCandidate, ...]:
        posts = self._fetch_owner_posts(
            group_id=scope.planet_id,
            group_name=scope.planet_name,
            owner_id=scope.owner_id,
            owner_name=scope.owner_name,
            limit=limit,
        )
        return tuple(
            TopicCandidate(
                post.payload.topic_id,
                scope,
                post.payload.published_at,
                post.payload.text,
            )
            for post in posts[:limit]
        )

    def read_snapshot(self, candidate: TopicCandidate) -> TopicSnapshot:
        if self._read_snapshot is None:
            raise NotImplementedError("Web snapshot reader is not configured")
        return self._read_snapshot(candidate)


class TopicReader:
    """Select a topic source while keeping source policy out of callers."""

    def __init__(self, *, cli: TopicAdapter | None, web: TopicAdapter) -> None:
        self._cli = cli
        self._web = web

    def discover(self, scope: TopicScope, *, limit: int = 30) -> tuple[TopicCandidate, ...]:
        if self._cli is None:
            return self._web.discover(scope, limit=limit)
        try:
            return self._cli.discover(scope, limit=limit)
        except Exception as error:
            if not is_skill_permission_error(error):
                raise
            return self._web.discover(scope, limit=limit)

    def read_snapshot(self, candidate: TopicCandidate) -> TopicSnapshot:
        if self._cli is None:
            return self._web.read_snapshot(candidate)
        try:
            return self._cli.read_snapshot(candidate)
        except Exception as error:
            if not is_skill_permission_error(error):
                raise
            return self._web.read_snapshot(candidate)
