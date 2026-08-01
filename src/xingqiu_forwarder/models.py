from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PostState(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    PAUSED = "paused"
    NEEDS_ATTENTION = "needs_attention"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class DeliveryState(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    UNCERTAIN = "uncertain"
    CANCELLED = "cancelled"


class SendSessionKind(StrEnum):
    REAL = "real"
    TEST = "test"


class SendOutcome(StrEnum):
    SENT = "sent"
    PAUSED = "paused"
    UNCERTAIN = "uncertain"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SendSessionState(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    PAUSED = "paused"
    UNCERTAIN = "uncertain"
    FAILED = "failed"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class TargetType(StrEnum):
    GROUP = "group"
    PERSON = "person"


class ValidationStatus(StrEnum):
    PENDING = "pending"
    VALID = "valid"
    FAILED = "failed"


@dataclass(frozen=True)
class TargetGroup:
    id: int
    name: str
    position: int
    enabled: bool
    added_at: str


@dataclass(frozen=True)
class MonitoredPlanet:
    planet_id: str
    planet_name: str
    owner_id: str
    owner_name: str
    enabled: bool
    baseline_topic_ids: tuple[str, ...]
    added_at: str


@dataclass(frozen=True)
class WechatTarget:
    target_id: str
    target_type: TargetType
    display_name: str
    validation_status: ValidationStatus
    validated_at: str | None
    stable_key: str


@dataclass(frozen=True)
class ForwardRoute:
    route_id: str
    planet_id: str
    planet_name: str
    owner_id: str
    owner_name: str
    target_id: str
    target_name: str
    target_type: TargetType
    enabled: bool
    position: int
    validation_status: ValidationStatus
    confirmation_status: str
    duplicate_of_route_id: str | None
    effective_from: str


@dataclass(frozen=True)
class PostComment:
    comment_id: str
    author_name: str
    published_at: str
    text: str
    depth: int = 0
    reply_to: str = ""
    quote: str = ""
    image_urls: tuple[str, ...] = ()
    attachments: tuple[dict[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["image_urls"] = list(self.image_urls)
        value["attachments"] = [dict(item) for item in self.attachments]
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PostComment":
        return cls(
            comment_id=str(value.get("comment_id", "")),
            author_name=str(value.get("author_name", "")),
            published_at=str(value.get("published_at", "")),
            text=str(value.get("text", "")),
            depth=max(0, int(value.get("depth", 0) or 0)),
            reply_to=str(value.get("reply_to", "")),
            quote=str(value.get("quote", "")),
            image_urls=tuple(str(item) for item in value.get("image_urls", [])),
            attachments=tuple(
                dict(item) for item in value.get("attachments", []) if isinstance(item, dict)
            ),
        )


@dataclass(frozen=True)
class PostPayload:
    topic_id: str
    planet_id: str
    planet_name: str
    owner_id: str
    owner_name: str
    published_at: str
    text: str
    source_url: str = ""
    source_images: list[str] = field(default_factory=list)
    source_files: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, str]] = field(default_factory=list)
    comments: list[PostComment] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PostPayload":
        return cls(
            topic_id=str(value["topic_id"]),
            planet_id=str(value["planet_id"]),
            planet_name=str(value["planet_name"]),
            owner_id=str(value["owner_id"]),
            owner_name=str(value["owner_name"]),
            published_at=str(value["published_at"]),
            text=str(value["text"]),
            source_url=str(value.get("source_url", "")),
            source_images=[str(item) for item in value.get("source_images", [])],
            source_files=[dict(item) for item in value.get("source_files", [])],
            links=[dict(item) for item in value.get("links", [])],
            comments=[
                PostComment.from_dict(dict(item))
                for item in value.get("comments", [])
                if isinstance(item, dict)
            ],
        )


@dataclass(frozen=True)
class ContentSnapshot:
    snapshot_id: int
    payload: PostPayload
    content_hash: str
    captured_at: str


@dataclass(frozen=True)
class Delivery:
    id: int
    post_id: int
    topic_id: str
    target_group_id: int | None
    target_name: str
    target_order: int
    page_index: int
    state: DeliveryState
    error: str | None
    updated_at: str
    target_id: str = ""
    target_type: TargetType = TargetType.GROUP
    retry_count: int = 0


@dataclass(frozen=True)
class StoredPostAsset:
    encrypted_path: Path
    media_type: str
    display_name: str
    byte_size: int


@dataclass(frozen=True)
class TestSendSession:
    id: int
    kind: SendSessionKind
    state: SendSessionState
    asset_path: Path
    detail: str
    created_at: str
    updated_at: str
