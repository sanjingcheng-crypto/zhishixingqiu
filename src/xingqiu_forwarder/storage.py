from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

from .models import (
    ContentSnapshot,
    Delivery,
    DeliveryState,
    ForwardRoute,
    MonitoredPlanet,
    PostPayload,
    PostState,
    SendOutcome,
    SendSessionKind,
    SendSessionState,
    StoredPostAsset,
    TargetGroup,
    TargetType,
    TestSendSession,
    ValidationStatus,
    WechatTarget,
    utc_now_iso,
)
from .security import Protector
from .send_state import transition_send_session
from .version import DATA_SCHEMA_VERSION


SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS article_list_cache (
    account_id TEXT NOT NULL,
    planet_id TEXT NOT NULL,
    payload BLOB NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(account_id, planet_id)
);

CREATE TABLE IF NOT EXISTS target_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    position INTEGER NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS monitored_planets (
    planet_id TEXT PRIMARY KEY,
    planet_name TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    baseline_topic_ids TEXT NOT NULL DEFAULT '[]',
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wechat_targets (
    target_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    display_name TEXT NOT NULL UNIQUE,
    stable_key TEXT NOT NULL UNIQUE,
    validation_status TEXT NOT NULL,
    validated_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS forward_routes (
    route_id TEXT PRIMARY KEY,
    planet_id TEXT NOT NULL REFERENCES monitored_planets(planet_id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES wechat_targets(target_id) ON DELETE RESTRICT,
    enabled INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL,
    validation_status TEXT NOT NULL,
    confirmation_status TEXT NOT NULL DEFAULT 'pending',
    duplicate_of_route_id TEXT,
    effective_from TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topic_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    planet_id TEXT NOT NULL REFERENCES monitored_planets(planet_id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    published_at TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    eligible_at TEXT NOT NULL,
    status TEXT NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT,
    last_error TEXT,
    route_snapshot TEXT NOT NULL DEFAULT '[]',
    UNIQUE(planet_id, topic_id)
);

CREATE TABLE IF NOT EXISTS content_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    planet_id TEXT NOT NULL,
    source_topic_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    payload BLOB NOT NULL,
    captured_at TEXT NOT NULL,
    UNIQUE(planet_id, source_topic_id, content_hash)
);

CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id TEXT NOT NULL UNIQUE,
    planet_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    published_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    payload BLOB NOT NULL,
    state TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    completed_at TEXT,
    last_error TEXT
    ,snapshot_id INTEGER REFERENCES content_snapshots(id)
);

CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    encrypted_path TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    media_type TEXT NOT NULL DEFAULT 'image',
    display_name TEXT NOT NULL DEFAULT '',
    byte_size INTEGER NOT NULL DEFAULT 0,
    UNIQUE(post_id, page_index)
);

CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    target_group_id INTEGER REFERENCES target_groups(id) ON DELETE SET NULL,
    target_name TEXT NOT NULL,
    target_order INTEGER NOT NULL,
    page_index INTEGER NOT NULL,
    state TEXT NOT NULL,
    error TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(post_id, target_order, page_index)
);

CREATE TABLE IF NOT EXISTS test_send_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'test',
    state TEXT NOT NULL,
    asset_path TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_posts_state ON posts(state, published_at);
CREATE INDEX IF NOT EXISTS idx_deliveries_state ON deliveries(state, post_id, target_order, page_index);
CREATE INDEX IF NOT EXISTS idx_test_send_sessions_state ON test_send_sessions(state, id);
CREATE INDEX IF NOT EXISTS idx_routes_planet ON forward_routes(planet_id, enabled, position);
CREATE INDEX IF NOT EXISTS idx_candidates_due ON topic_candidates(status, eligible_at, next_retry_at);
"""


class Storage:
    def __init__(self, database: Path, protector: Protector) -> None:
        self.database = database
        self.protector = protector
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def initialize(self) -> None:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            page_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(pages)").fetchall()
            }
            if "media_type" not in page_columns:
                connection.execute(
                    "ALTER TABLE pages ADD COLUMN media_type TEXT NOT NULL DEFAULT 'image'"
                )
            if "display_name" not in page_columns:
                connection.execute(
                    "ALTER TABLE pages ADD COLUMN display_name TEXT NOT NULL DEFAULT ''"
                )
            if "byte_size" not in page_columns:
                connection.execute(
                    "ALTER TABLE pages ADD COLUMN byte_size INTEGER NOT NULL DEFAULT 0"
                )
            post_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(posts)").fetchall()
            }
            for column, declaration in (
                ("source_topic_id", "TEXT NOT NULL DEFAULT ''"),
                ("eligible_at", "TEXT"),
                ("fetched_at", "TEXT"),
                ("force_resend", "INTEGER NOT NULL DEFAULT 0"),
                ("snapshot_id", "INTEGER"),
            ):
                if column not in post_columns:
                    connection.execute(f"ALTER TABLE posts ADD COLUMN {column} {declaration}")
            connection.execute(
                "UPDATE posts SET source_topic_id = topic_id WHERE source_topic_id = ''"
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO content_snapshots(
                    planet_id, source_topic_id, content_hash, payload, captured_at
                )
                SELECT planet_id, source_topic_id, content_hash, payload,
                       COALESCE(fetched_at, discovered_at)
                FROM posts WHERE snapshot_id IS NULL
                """
            )
            connection.execute(
                """
                UPDATE posts
                SET snapshot_id = (
                    SELECT s.id FROM content_snapshots s
                    WHERE s.planet_id = posts.planet_id
                      AND s.source_topic_id = posts.source_topic_id
                      AND s.content_hash = posts.content_hash
                )
                WHERE snapshot_id IS NULL
                """
            )
            delivery_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(deliveries)").fetchall()
            }
            for column, declaration in (
                ("target_id", "TEXT NOT NULL DEFAULT ''"),
                ("target_type", "TEXT NOT NULL DEFAULT 'group'"),
                ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
                ("failure_indicator_count", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if column not in delivery_columns:
                    connection.execute(
                        f"ALTER TABLE deliveries ADD COLUMN {column} {declaration}"
                    )
            self._migrate_legacy_routes(connection)
            connection.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES('schema_version', ?)",
                (str(DATA_SCHEMA_VERSION),),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _setting_from_connection(
        connection: sqlite3.Connection,
        key: str,
        default: Any = None,
    ) -> Any:
        row = connection.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return default if row is None else json.loads(row["value"])

    def _migrate_legacy_routes(self, connection: sqlite3.Connection) -> None:
        migrated = connection.execute(
            "SELECT value FROM metadata WHERE key = 'v2_routes_migrated'"
        ).fetchone()
        if migrated:
            return
        planet_id = str(self._setting_from_connection(connection, "planet_id", "") or "")
        planet_name = str(self._setting_from_connection(connection, "planet_name", "") or "")
        owner_id = str(self._setting_from_connection(connection, "owner_id", "") or "")
        owner_name = str(self._setting_from_connection(connection, "owner_name", "") or "")
        legacy_groups = connection.execute(
            "SELECT id, name, position, added_at FROM target_groups ORDER BY position"
        ).fetchall()
        if not all((planet_id, planet_name, owner_id, owner_name)) or not legacy_groups:
            return
        now = utc_now_iso()
        connection.execute(
            """
            INSERT OR IGNORE INTO monitored_planets(
                planet_id, planet_name, owner_id, owner_name, enabled,
                baseline_topic_ids, added_at, updated_at
            ) VALUES(?, ?, ?, ?, 0, '[]', ?, ?)
            """,
            (planet_id, planet_name, owner_id, owner_name, now, now),
        )
        for row in legacy_groups:
            name = str(row["name"])
            target_id = uuid.uuid4().hex
            stable_key = self._target_stable_key(TargetType.GROUP, name)
            existing = connection.execute(
                "SELECT target_id FROM wechat_targets WHERE display_name = ?", (name,)
            ).fetchone()
            if existing:
                target_id = str(existing["target_id"])
            else:
                connection.execute(
                    """
                    INSERT INTO wechat_targets(
                        target_id, target_type, display_name, stable_key,
                        validation_status, validated_at, created_at, updated_at
                    ) VALUES(?, 'group', ?, ?, 'pending', NULL, ?, ?)
                    """,
                    (target_id, name, stable_key, now, now),
                )
            connection.execute(
                """
                INSERT INTO forward_routes(
                    route_id, planet_id, target_id, enabled, position,
                    validation_status, confirmation_status, duplicate_of_route_id,
                    effective_from, created_at, updated_at
                ) VALUES(?, ?, ?, 0, ?, 'pending', 'pending', NULL, ?, ?, ?)
                """,
                (uuid.uuid4().hex, planet_id, target_id, int(row["position"]), now, now, now),
            )
            connection.execute(
                """
                UPDATE deliveries
                SET target_id = ?, target_type = 'group'
                WHERE target_group_id = ? AND target_id = ''
                """,
                (target_id, int(row["id"])),
            )
        connection.execute(
            "INSERT INTO metadata(key, value) VALUES('v2_routes_migrated', '1')"
        )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def set_setting(self, key: str, value: Any) -> None:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, encoded, utc_now_iso()),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connect() as connection:
            row = connection.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return default if row is None else json.loads(row["value"])

    def save_content_snapshot(self, payload: PostPayload) -> ContentSnapshot:
        serialized = json.dumps(
            payload.to_dict(), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        content_hash = hashlib.sha256(serialized).hexdigest()
        captured_at = utc_now_iso()
        encrypted_payload = self.protector.protect(serialized)
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO content_snapshots(
                    planet_id, source_topic_id, content_hash, payload, captured_at
                ) VALUES(?, ?, ?, ?, ?)
                """,
                (
                    payload.planet_id,
                    payload.topic_id,
                    content_hash,
                    encrypted_payload,
                    captured_at,
                ),
            )
            row = connection.execute(
                """
                SELECT id, payload, content_hash, captured_at
                FROM content_snapshots
                WHERE planet_id = ? AND source_topic_id = ? AND content_hash = ?
                """,
                (payload.planet_id, payload.topic_id, content_hash),
            ).fetchone()
        assert row is not None
        return self._content_snapshot_from_row(row)

    def get_content_snapshot(self, snapshot_id: int) -> ContentSnapshot:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id, payload, content_hash, captured_at
                FROM content_snapshots WHERE id = ?
                """,
                (snapshot_id,),
            ).fetchone()
        if row is None:
            raise KeyError(snapshot_id)
        return self._content_snapshot_from_row(row)

    def _content_snapshot_from_row(self, row: sqlite3.Row) -> ContentSnapshot:
        decrypted = self.protector.unprotect(row["payload"])
        payload = PostPayload.from_dict(json.loads(decrypted.decode("utf-8")))
        return ContentSnapshot(
            snapshot_id=int(row["id"]),
            payload=payload,
            content_hash=str(row["content_hash"]),
            captured_at=str(row["captured_at"]),
        )

    def set_article_list_cache(
        self,
        account_id: str,
        planet_id: str,
        value: dict[str, Any],
    ) -> None:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        encrypted = self.protector.protect(encoded)
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO article_list_cache(account_id, planet_id, payload, updated_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(account_id, planet_id) DO UPDATE SET
                    payload=excluded.payload,
                    updated_at=excluded.updated_at
                """,
                (str(account_id), str(planet_id), encrypted, utc_now_iso()),
            )

    def get_article_list_cache(
        self,
        account_id: str,
        planet_id: str,
    ) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT payload FROM article_list_cache
                WHERE account_id = ? AND planet_id = ?
                """,
                (str(account_id), str(planet_id)),
            ).fetchone()
        if row is None:
            return None
        try:
            decoded = self.protector.unprotect(bytes(row["payload"])).decode("utf-8")
            value = json.loads(decoded)
            if not isinstance(value, dict):
                raise ValueError("文章缓存格式不正确")
            return value
        except Exception:
            with self.connect() as connection:
                connection.execute(
                    """
                    DELETE FROM article_list_cache
                    WHERE account_id = ? AND planet_id = ?
                    """,
                    (str(account_id), str(planet_id)),
                )
            return None

    @staticmethod
    def _target_stable_key(target_type: TargetType | str, display_name: str) -> str:
        normalized_type = TargetType(str(target_type))
        clean_name = display_name.strip()
        return hashlib.sha256(
            f"{normalized_type.value}\n{clean_name}".encode("utf-8")
        ).hexdigest()

    def list_monitored_planets(self) -> list[MonitoredPlanet]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT planet_id, planet_name, owner_id, owner_name, enabled,
                       baseline_topic_ids, added_at
                FROM monitored_planets
                ORDER BY added_at, planet_name
                """
            ).fetchall()
        return [
            MonitoredPlanet(
                planet_id=str(row["planet_id"]),
                planet_name=str(row["planet_name"]),
                owner_id=str(row["owner_id"]),
                owner_name=str(row["owner_name"]),
                enabled=bool(row["enabled"]),
                baseline_topic_ids=tuple(json.loads(row["baseline_topic_ids"] or "[]")),
                added_at=str(row["added_at"]),
            )
            for row in rows
        ]

    def upsert_monitored_planet(
        self,
        planet_id: str,
        planet_name: str,
        owner_id: str,
        owner_name: str,
        *,
        enabled: bool | None = None,
    ) -> MonitoredPlanet:
        values = tuple(value.strip() for value in (planet_id, planet_name, owner_id, owner_name))
        if not all(values):
            raise ValueError("知识星球和星主信息不完整")
        clean_planet_id, clean_planet_name, clean_owner_id, clean_owner_name = values
        now = utc_now_iso()
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT enabled, baseline_topic_ids, added_at FROM monitored_planets WHERE planet_id = ?",
                (clean_planet_id,),
            ).fetchone()
            if existing is None:
                count = int(
                    connection.execute("SELECT COUNT(*) FROM monitored_planets").fetchone()[0]
                )
                if count >= 10:
                    raise ValueError("最多监控 10 个知识星球")
                stored_enabled = bool(enabled) if enabled is not None else False
                connection.execute(
                    """
                    INSERT INTO monitored_planets(
                        planet_id, planet_name, owner_id, owner_name, enabled,
                        baseline_topic_ids, added_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, '[]', ?, ?)
                    """,
                    (
                        clean_planet_id,
                        clean_planet_name,
                        clean_owner_id,
                        clean_owner_name,
                        int(stored_enabled),
                        now,
                        now,
                    ),
                )
                baseline: tuple[str, ...] = ()
                added_at = now
            else:
                stored_enabled = bool(existing["enabled"]) if enabled is None else bool(enabled)
                connection.execute(
                    """
                    UPDATE monitored_planets
                    SET planet_name = ?, owner_id = ?, owner_name = ?, enabled = ?, updated_at = ?
                    WHERE planet_id = ?
                    """,
                    (
                        clean_planet_name,
                        clean_owner_id,
                        clean_owner_name,
                        int(stored_enabled),
                        now,
                        clean_planet_id,
                    ),
                )
                baseline = tuple(json.loads(existing["baseline_topic_ids"] or "[]"))
                added_at = str(existing["added_at"])
        return MonitoredPlanet(
            clean_planet_id,
            clean_planet_name,
            clean_owner_id,
            clean_owner_name,
            stored_enabled,
            baseline,
            added_at,
        )

    def set_planet_baseline(
        self,
        planet_id: str,
        topic_ids: Sequence[str],
        *,
        enabled: bool = True,
    ) -> None:
        values = list(dict.fromkeys(str(item) for item in topic_ids if str(item)))[:500]
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE monitored_planets
                SET baseline_topic_ids = ?, enabled = ?, updated_at = ?
                WHERE planet_id = ?
                """,
                (json.dumps(values), int(enabled), utc_now_iso(), str(planet_id)),
            )
        if cursor.rowcount != 1:
            raise ValueError("监控星球不存在")

    def commit_monitor_activation(
        self,
        baselines: dict[str, Sequence[str]],
    ) -> None:
        """Commit every persistent monitor invariant as one database change."""
        now = utc_now_iso()
        with self.transaction() as connection:
            for planet_id, topic_ids in baselines.items():
                values = list(
                    dict.fromkeys(str(item) for item in topic_ids if str(item))
                )[:500]
                cursor = connection.execute(
                    """
                    UPDATE monitored_planets
                    SET baseline_topic_ids = ?, enabled = 1, updated_at = ?
                    WHERE planet_id = ?
                    """,
                    (json.dumps(values), now, str(planet_id)),
                )
                if cursor.rowcount != 1:
                    raise ValueError(f"监控星球不存在：{planet_id}")
            for key, value in (
                ("monitor_enabled", True),
                ("onboarding_completed", True),
            ):
                connection.execute(
                    """
                    INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)
                    ON CONFLICT(key) DO UPDATE
                    SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (
                        key,
                        json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                        now,
                    ),
                )

    def commit_monitor_intervals(
        self, skill_minutes: int, browser_hours: int
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as connection:
            for key, value in (
                ("skill_interval", int(skill_minutes)),
                ("browser_interval", int(browser_hours)),
            ):
                connection.execute(
                    """
                    INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)
                    ON CONFLICT(key) DO UPDATE
                    SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(value), now),
                )

    def commit_monitor_disabled(self) -> None:
        self.set_setting("monitor_enabled", False)

    def set_planet_enabled(self, planet_id: str, enabled: bool) -> None:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT 1 FROM monitored_planets WHERE planet_id = ?", (str(planet_id),)
            ).fetchone()
            if row is None:
                raise ValueError("监控星球不存在")
            connection.execute(
                "UPDATE monitored_planets SET enabled = ?, updated_at = ? WHERE planet_id = ?",
                (int(enabled), utc_now_iso(), str(planet_id)),
            )
            if not enabled:
                connection.execute(
                    """
                    UPDATE topic_candidates
                    SET status = 'cancelled', last_error = '该星球的全部路由已停用'
                    WHERE planet_id = ? AND status IN ('waiting', 'retry')
                    """,
                    (str(planet_id),),
                )

    def list_wechat_targets(self) -> list[WechatTarget]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT target_id, target_type, display_name, validation_status,
                       validated_at, stable_key
                FROM wechat_targets ORDER BY display_name
                """
            ).fetchall()
        return [self._wechat_target_from_row(row) for row in rows]

    @staticmethod
    def _wechat_target_from_row(row: sqlite3.Row) -> WechatTarget:
        return WechatTarget(
            target_id=str(row["target_id"]),
            target_type=TargetType(str(row["target_type"])),
            display_name=str(row["display_name"]),
            validation_status=ValidationStatus(str(row["validation_status"])),
            validated_at=None if row["validated_at"] is None else str(row["validated_at"]),
            stable_key=str(row["stable_key"]),
        )

    def save_wechat_target(
        self,
        display_name: str,
        target_type: TargetType | str,
        *,
        validation_status: ValidationStatus | str = ValidationStatus.VALID,
        stable_key: str | None = None,
    ) -> WechatTarget:
        clean_name = display_name.strip()
        if not clean_name:
            raise ValueError("微信目标名称不能为空")
        normalized_type = TargetType(str(target_type))
        normalized_status = ValidationStatus(str(validation_status))
        key = stable_key or self._target_stable_key(normalized_type, clean_name)
        now = utc_now_iso()
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM wechat_targets WHERE display_name = ?", (clean_name,)
            ).fetchone()
            if existing is not None:
                if str(existing["target_type"]) != normalized_type.value:
                    raise ValueError(
                        "微信群和微信个人中存在同名目标，请先修改群名或好友备注名"
                    )
                connection.execute(
                    """
                    UPDATE wechat_targets
                    SET validation_status = ?, validated_at = ?, updated_at = ?, stable_key = ?
                    WHERE target_id = ?
                    """,
                    (
                        normalized_status.value,
                        now if normalized_status is ValidationStatus.VALID else None,
                        now,
                        key,
                        existing["target_id"],
                    ),
                )
                target_id = str(existing["target_id"])
            else:
                target_id = uuid.uuid4().hex
                connection.execute(
                    """
                    INSERT INTO wechat_targets(
                        target_id, target_type, display_name, stable_key,
                        validation_status, validated_at, created_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_id,
                        normalized_type.value,
                        clean_name,
                        key,
                        normalized_status.value,
                        now if normalized_status is ValidationStatus.VALID else None,
                        now,
                        now,
                    ),
                )
            row = connection.execute(
                "SELECT * FROM wechat_targets WHERE target_id = ?", (target_id,)
            ).fetchone()
        assert row is not None
        return self._wechat_target_from_row(row)

    def add_forward_route(
        self,
        planet_id: str,
        target_id: str,
        *,
        enabled: bool = False,
        effective_from: str | None = None,
    ) -> ForwardRoute:
        now = utc_now_iso()
        with self.transaction() as connection:
            planet = connection.execute(
                "SELECT 1 FROM monitored_planets WHERE planet_id = ?", (str(planet_id),)
            ).fetchone()
            target = connection.execute(
                "SELECT validation_status FROM wechat_targets WHERE target_id = ?",
                (str(target_id),),
            ).fetchone()
            if planet is None or target is None:
                raise ValueError("知识星球或微信目标不存在")
            duplicate = connection.execute(
                """
                SELECT route_id FROM forward_routes
                WHERE planet_id = ? AND target_id = ?
                ORDER BY created_at LIMIT 1
                """,
                (str(planet_id), str(target_id)),
            ).fetchone()
            if enabled and duplicate is None:
                active_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM forward_routes WHERE enabled = 1"
                    ).fetchone()[0]
                )
                if active_count >= 50:
                    raise ValueError("最多启用 50 条转发规则")
            route_id = uuid.uuid4().hex
            position = int(
                connection.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM forward_routes WHERE planet_id = ?",
                    (str(planet_id),),
                ).fetchone()[0]
            )
            duplicate_id = None if duplicate is None else str(duplicate["route_id"])
            route_enabled = bool(enabled and duplicate_id is None)
            validation = str(target["validation_status"])
            connection.execute(
                """
                INSERT INTO forward_routes(
                    route_id, planet_id, target_id, enabled, position,
                    validation_status, confirmation_status, duplicate_of_route_id,
                    effective_from, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                """,
                (
                    route_id,
                    str(planet_id),
                    str(target_id),
                    int(route_enabled),
                    position,
                    validation,
                    duplicate_id,
                    effective_from or now,
                    now,
                    now,
                ),
            )
        return next(route for route in self.list_forward_routes() if route.route_id == route_id)

    def list_forward_routes(self, planet_id: str | None = None) -> list[ForwardRoute]:
        parameters: tuple[Any, ...] = ()
        where = ""
        if planet_id is not None:
            where = "WHERE r.planet_id = ?"
            parameters = (str(planet_id),)
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT r.*, p.planet_name, p.owner_id, p.owner_name,
                       t.display_name, t.target_type
                FROM forward_routes r
                JOIN monitored_planets p ON p.planet_id = r.planet_id
                JOIN wechat_targets t ON t.target_id = r.target_id
                {where}
                ORDER BY p.added_at, r.position, r.created_at
                """,
                parameters,
            ).fetchall()
        return [self._forward_route_from_row(row) for row in rows]

    @staticmethod
    def _forward_route_from_row(row: sqlite3.Row) -> ForwardRoute:
        return ForwardRoute(
            route_id=str(row["route_id"]),
            planet_id=str(row["planet_id"]),
            planet_name=str(row["planet_name"]),
            owner_id=str(row["owner_id"]),
            owner_name=str(row["owner_name"]),
            target_id=str(row["target_id"]),
            target_name=str(row["display_name"]),
            target_type=TargetType(str(row["target_type"])),
            enabled=bool(row["enabled"]),
            position=int(row["position"]),
            validation_status=ValidationStatus(str(row["validation_status"])),
            confirmation_status=str(row["confirmation_status"]),
            duplicate_of_route_id=(
                None
                if row["duplicate_of_route_id"] is None
                else str(row["duplicate_of_route_id"])
            ),
            effective_from=str(row["effective_from"]),
        )

    def set_forward_route_enabled(self, route_id: str, enabled: bool) -> None:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM forward_routes WHERE route_id = ?", (str(route_id),)
            ).fetchone()
            if row is None:
                raise ValueError("转发规则不存在")
            if enabled:
                if row["duplicate_of_route_id"]:
                    raise ValueError("重复规则不能启用，请先删除重复项")
                if str(row["validation_status"]) != ValidationStatus.VALID.value:
                    raise ValueError("微信目标尚未验证，不能启用")
                active_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM forward_routes WHERE enabled = 1 AND route_id <> ?",
                        (str(route_id),),
                    ).fetchone()[0]
                )
                if active_count >= 50:
                    raise ValueError("最多启用 50 条转发规则")
            connection.execute(
                "UPDATE forward_routes SET enabled = ?, updated_at = ? WHERE route_id = ?",
                (int(enabled), utc_now_iso(), str(route_id)),
            )
            planet_id = str(row["planet_id"])
            planet_enabled = connection.execute(
                "SELECT 1 FROM forward_routes WHERE planet_id = ? AND enabled = 1 LIMIT 1",
                (planet_id,),
            ).fetchone()
            connection.execute(
                "UPDATE monitored_planets SET enabled = ?, updated_at = ? WHERE planet_id = ?",
                (int(planet_enabled is not None), utc_now_iso(), planet_id),
            )

    def invalidate_all_routes(self, reason: str = "账号已切换，请重新验证") -> None:
        now = utc_now_iso()
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE forward_routes
                SET enabled = 0, validation_status = 'pending',
                    confirmation_status = 'pending', updated_at = ?
                """,
                (now,),
            )
            connection.execute(
                "UPDATE wechat_targets SET validation_status = 'pending', validated_at = NULL, updated_at = ?",
                (now,),
            )
            connection.execute(
                "UPDATE monitored_planets SET enabled = 0, baseline_topic_ids = '[]', updated_at = ?",
                (now,),
            )
            connection.execute(
                """
                UPDATE topic_candidates SET status = 'cancelled', last_error = ?
                WHERE status IN ('waiting', 'retry')
                """,
                (reason[:500],),
            )

    def revalidate_forward_route(
        self,
        route_id: str,
        *,
        target_type: TargetType | str,
        stable_key: str,
    ) -> ForwardRoute:
        normalized_type = TargetType(str(target_type))
        now = utc_now_iso()
        with self.transaction() as connection:
            row = connection.execute(
                """
                SELECT r.target_id, t.display_name
                FROM forward_routes r
                JOIN wechat_targets t ON t.target_id = r.target_id
                WHERE r.route_id = ?
                """,
                (str(route_id),),
            ).fetchone()
            if row is None:
                raise ValueError("转发规则不存在")
            conflict = connection.execute(
                "SELECT target_id FROM wechat_targets WHERE stable_key = ? AND target_id <> ?",
                (str(stable_key), str(row["target_id"])),
            ).fetchone()
            if conflict:
                raise ValueError("该微信对象已由另一目标占用，请处理重复目标")
            connection.execute(
                """
                UPDATE wechat_targets
                SET target_type = ?, stable_key = ?, validation_status = 'valid',
                    validated_at = ?, updated_at = ?
                WHERE target_id = ?
                """,
                (
                    normalized_type.value,
                    str(stable_key),
                    now,
                    now,
                    str(row["target_id"]),
                ),
            )
            connection.execute(
                """
                UPDATE forward_routes
                SET validation_status = 'valid', confirmation_status = 'pending', updated_at = ?
                WHERE route_id = ?
                """,
                (now, str(route_id)),
            )
        return next(
            route for route in self.list_forward_routes() if route.route_id == str(route_id)
        )

    def confirm_enabled_routes(self) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE forward_routes
                SET confirmation_status = 'confirmed', updated_at = ?
                WHERE enabled = 1 AND validation_status = 'valid'
                  AND duplicate_of_route_id IS NULL
                """,
                (utc_now_iso(),),
            )

    def remove_forward_route(self, route_id: str) -> None:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT planet_id, position FROM forward_routes WHERE route_id = ?",
                (str(route_id),),
            ).fetchone()
            if row is None:
                return
            connection.execute("DELETE FROM forward_routes WHERE route_id = ?", (str(route_id),))
            connection.execute(
                """
                UPDATE forward_routes SET duplicate_of_route_id = NULL, updated_at = ?
                WHERE duplicate_of_route_id = ?
                """,
                (utc_now_iso(), str(route_id)),
            )
            remaining = connection.execute(
                "SELECT route_id, target_id FROM forward_routes WHERE planet_id = ? ORDER BY position, created_at",
                (str(row["planet_id"]),),
            ).fetchall()
            first_by_target: dict[str, str] = {}
            for position, item in enumerate(remaining):
                target_id = str(item["target_id"])
                duplicate_of = first_by_target.get(target_id)
                if duplicate_of is None:
                    first_by_target[target_id] = str(item["route_id"])
                connection.execute(
                    """
                    UPDATE forward_routes
                    SET position = ?, duplicate_of_route_id = ?,
                        enabled = CASE WHEN ? IS NULL THEN enabled ELSE 0 END,
                        updated_at = ?
                    WHERE route_id = ?
                    """,
                    (position, duplicate_of, duplicate_of, utc_now_iso(), item["route_id"]),
                )
            active_count = connection.execute(
                """
                SELECT COUNT(*) FROM forward_routes
                WHERE planet_id = ? AND enabled = 1
                  AND validation_status = 'valid'
                  AND duplicate_of_route_id IS NULL
                """,
                (str(row["planet_id"]),),
            ).fetchone()[0]
            if int(active_count) == 0:
                now = utc_now_iso()
                connection.execute(
                    "UPDATE monitored_planets SET enabled = 0, updated_at = ? WHERE planet_id = ?",
                    (now, str(row["planet_id"])),
                )
                connection.execute(
                    """
                    UPDATE topic_candidates
                    SET status = 'cancelled', last_error = '该星球已无启用规则'
                    WHERE planet_id = ? AND status IN ('waiting', 'retry')
                    """,
                    (str(row["planet_id"]),),
                )

    def reorder_forward_route(self, route_id: str, offset: int) -> None:
        if offset not in (-1, 1):
            raise ValueError("规则每次只能上移或下移一位")
        with self.transaction() as connection:
            current = connection.execute(
                "SELECT planet_id, position FROM forward_routes WHERE route_id = ?",
                (str(route_id),),
            ).fetchone()
            if current is None:
                raise ValueError("转发规则不存在")
            destination = int(current["position"]) + offset
            other = connection.execute(
                """
                SELECT route_id FROM forward_routes
                WHERE planet_id = ? AND position = ?
                """,
                (str(current["planet_id"]), destination),
            ).fetchone()
            if other is None:
                return
            connection.execute(
                "UPDATE forward_routes SET position = -1 WHERE route_id = ?",
                (str(route_id),),
            )
            connection.execute(
                "UPDATE forward_routes SET position = ?, updated_at = ? WHERE route_id = ?",
                (int(current["position"]), utc_now_iso(), str(other["route_id"])),
            )
            connection.execute(
                "UPDATE forward_routes SET position = ?, updated_at = ? WHERE route_id = ?",
                (destination, utc_now_iso(), str(route_id)),
            )

    def enabled_routes_for_planet(
        self,
        planet_id: str,
        *,
        published_at: str | None = None,
    ) -> list[ForwardRoute]:
        routes = [
            route
            for route in self.list_forward_routes(planet_id)
            if route.enabled
            and route.validation_status is ValidationStatus.VALID
            and route.duplicate_of_route_id is None
        ]
        return routes

    def add_topic_candidate(
        self,
        *,
        planet_id: str,
        owner_id: str,
        topic_id: str,
        published_at: str,
        eligible_at: str,
        route_ids: Sequence[str],
        discovered_at: str | None = None,
    ) -> int:
        now = discovered_at or utc_now_iso()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO topic_candidates(
                    planet_id, owner_id, topic_id, published_at, discovered_at,
                    eligible_at, status, route_snapshot
                ) VALUES(?, ?, ?, ?, ?, ?, 'waiting', ?)
                """,
                (
                    str(planet_id),
                    str(owner_id),
                    str(topic_id),
                    str(published_at),
                    now,
                    str(eligible_at),
                    json.dumps(list(route_ids)),
                ),
            )
            row = connection.execute(
                "SELECT id FROM topic_candidates WHERE planet_id = ? AND topic_id = ?",
                (str(planet_id), str(topic_id)),
            ).fetchone()
        assert row is not None
        return int(row["id"])

    def due_topic_candidates(self, now: str | None = None) -> list[dict[str, Any]]:
        current = now or utc_now_iso()
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM topic_candidates
                WHERE status IN ('waiting', 'retry')
                  AND eligible_at <= ?
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                ORDER BY published_at, id
                """,
                (current, current),
            ).fetchall()
        return [
            {
                **dict(row),
                "route_snapshot": tuple(json.loads(row["route_snapshot"] or "[]")),
            }
            for row in rows
        ]

    def mark_topic_candidate(
        self,
        candidate_id: int,
        status: str,
        *,
        error: str = "",
        next_retry_at: str | None = None,
        increment_retry: bool = False,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE topic_candidates
                SET status = ?, last_error = ?, next_retry_at = ?,
                    retry_count = retry_count + ?
                WHERE id = ?
                """,
                (status, error[:500], next_retry_at, int(increment_retry), int(candidate_id)),
            )

    def list_topic_candidates(self, planet_id: str | None = None) -> list[dict[str, Any]]:
        where = "" if planet_id is None else "WHERE c.planet_id = ?"
        params: tuple[Any, ...] = () if planet_id is None else (str(planet_id),)
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT c.*, p.planet_name, p.owner_name
                FROM topic_candidates c
                JOIN monitored_planets p ON p.planet_id = c.planet_id
                {where}
                ORDER BY c.published_at DESC, c.id DESC
                """,
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_target_groups(self) -> list[TargetGroup]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT id, name, position, enabled, added_at FROM target_groups ORDER BY position"
            ).fetchall()
        return [
            TargetGroup(
                id=row["id"],
                name=row["name"],
                position=row["position"],
                enabled=bool(row["enabled"]),
                added_at=row["added_at"],
            )
            for row in rows
        ]

    def add_target_group(self, name: str) -> TargetGroup:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("群名不能为空")
        with self.transaction() as connection:
            count = connection.execute("SELECT COUNT(*) FROM target_groups").fetchone()[0]
            if count >= 10:
                raise ValueError("第一版最多配置 10 个微信群")
            duplicate = connection.execute(
                "SELECT 1 FROM target_groups WHERE name = ?", (clean_name,)
            ).fetchone()
            if duplicate:
                raise ValueError("不能重复添加同一个微信群")
            position = connection.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM target_groups"
            ).fetchone()[0]
            added_at = utc_now_iso()
            cursor = connection.execute(
                "INSERT INTO target_groups(name, position, enabled, added_at) VALUES(?, ?, 1, ?)",
                (clean_name, position, added_at),
            )
            target_id = int(cursor.lastrowid)
        return TargetGroup(target_id, clean_name, position, True, added_at)

    def replace_target_groups(self, names: Sequence[str]) -> list[TargetGroup]:
        clean_names = [str(name).strip() for name in names]
        if not clean_names:
            raise ValueError("目标群列表不能为空")
        if len(clean_names) > 10:
            raise ValueError("第一版最多配置 10 个微信群")
        if any(not name for name in clean_names):
            raise ValueError("群名不能为空")
        if len(set(clean_names)) != len(clean_names):
            raise ValueError("目标群列表不能包含重复群名")
        now = utc_now_iso()
        created: list[TargetGroup] = []
        with self.transaction() as connection:
            connection.execute("DELETE FROM target_groups")
            for position, name in enumerate(clean_names):
                cursor = connection.execute(
                    "INSERT INTO target_groups(name, position, enabled, added_at) VALUES(?, ?, 1, ?)",
                    (name, position, now),
                )
                created.append(
                    TargetGroup(int(cursor.lastrowid), name, position, True, now)
                )
        return created

    def reorder_target_groups(self, ordered_ids: Sequence[int]) -> None:
        current = self.list_target_groups()
        current_ids = {target.id for target in current}
        if set(ordered_ids) != current_ids or len(ordered_ids) != len(current_ids):
            raise ValueError("排序列表必须包含全部且不重复的目标群")
        with self.transaction() as connection:
            for target in current:
                connection.execute(
                    "UPDATE target_groups SET position = ? WHERE id = ?",
                    (target.position + 1000, target.id),
                )
            for position, target_id in enumerate(ordered_ids):
                connection.execute(
                    "UPDATE target_groups SET position = ? WHERE id = ?",
                    (position, target_id),
                )

    def remove_target_group(self, target_id: int) -> int:
        with self.transaction() as connection:
            pending = connection.execute(
                """
                SELECT COUNT(*) FROM deliveries
                WHERE target_group_id = ? AND state IN (?, ?, ?, ?)
                """,
                (
                    target_id,
                    DeliveryState.PENDING,
                    DeliveryState.SENDING,
                    DeliveryState.FAILED,
                    DeliveryState.UNCERTAIN,
                ),
            ).fetchone()[0]
            connection.execute(
                """
                UPDATE deliveries SET state = ?, error = ?, updated_at = ?
                WHERE target_group_id = ? AND state NOT IN (?, ?)
                """,
                (
                    DeliveryState.CANCELLED,
                    "目标群已由用户删除",
                    utc_now_iso(),
                    target_id,
                    DeliveryState.SENT,
                    DeliveryState.CANCELLED,
                ),
            )
            connection.execute("DELETE FROM target_groups WHERE id = ?", (target_id,))
            self._compact_positions(connection)
            self._refresh_all_post_states(connection)
        return int(pending)

    def _compact_positions(self, connection: sqlite3.Connection) -> None:
        ids = [row[0] for row in connection.execute("SELECT id FROM target_groups ORDER BY position")]
        for temporary, target_id in enumerate(ids, start=1000):
            connection.execute(
                "UPDATE target_groups SET position = ? WHERE id = ?", (temporary, target_id)
            )
        for position, target_id in enumerate(ids):
            connection.execute(
                "UPDATE target_groups SET position = ? WHERE id = ?", (position, target_id)
            )

    def enqueue_content_snapshot(
        self,
        snapshot_id: int,
        encrypted_pages: Sequence[tuple[str, int, int]],
        **kwargs: Any,
    ) -> int:
        snapshot = self.get_content_snapshot(snapshot_id)
        return self.enqueue_post(
            snapshot.payload,
            encrypted_pages,
            snapshot_id=snapshot.snapshot_id,
            **kwargs,
        )

    def enqueue_post(
        self,
        payload: PostPayload,
        encrypted_pages: Sequence[tuple[str, int, int]],
        *,
        queue_topic_id: str | None = None,
        encrypted_files: Sequence[tuple[str, str, int]] = (),
        route_ids: Sequence[str] | None = None,
        eligible_at: str | None = None,
        force_resend: bool = False,
        snapshot_id: int | None = None,
    ) -> int:
        routes = self.enabled_routes_for_planet(
            payload.planet_id,
            published_at=payload.published_at,
        )
        if route_ids is not None:
            allowed = {str(route_id) for route_id in route_ids}
            routes = [route for route in routes if route.route_id in allowed]
        legacy_targets = [target for target in self.list_target_groups() if target.enabled]
        targets: list[tuple[int | None, str, str, TargetType]] = []
        if routes:
            targets = [
                (None, route.target_id, route.target_name, route.target_type)
                for route in routes
            ]
        elif not self.list_forward_routes(payload.planet_id):
            targets = [
                (target.id, str(target.id), target.name, TargetType.GROUP)
                for target in legacy_targets
            ]
        if not targets:
            raise ValueError("至少需要一条已启用且已验证的转发规则")
        if not encrypted_pages and not encrypted_files:
            raise ValueError("帖子至少需要一张渲染图片或一个 PDF 文件")
        if snapshot_id is None:
            snapshot_id = self.save_content_snapshot(payload).snapshot_id
        serialized = json.dumps(payload.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        encrypted_payload = self.protector.protect(serialized)
        fingerprint = hashlib.sha256(
            "\n".join((payload.owner_name, payload.published_at, payload.text)).encode("utf-8")
        ).hexdigest()
        now = utc_now_iso()
        stored_topic_id = queue_topic_id or payload.topic_id
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT id FROM posts WHERE topic_id = ?", (stored_topic_id,)
            ).fetchone()
            if existing:
                return int(existing["id"])
            cursor = connection.execute(
                """
                INSERT INTO posts(
                    topic_id, planet_id, owner_id, published_at, content_hash,
                    payload, state, discovered_at, source_topic_id, eligible_at,
                    fetched_at, force_resend, snapshot_id
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stored_topic_id,
                    payload.planet_id,
                    payload.owner_id,
                    payload.published_at,
                    fingerprint,
                    encrypted_payload,
                    PostState.PENDING,
                    now,
                    payload.topic_id,
                    eligible_at,
                    now,
                    int(force_resend),
                    snapshot_id,
                ),
            )
            post_id = int(cursor.lastrowid)
            for page_index, (encrypted_path, width, height) in enumerate(encrypted_pages):
                connection.execute(
                    """
                    INSERT INTO pages(
                        post_id, page_index, encrypted_path, width, height,
                        media_type, display_name, byte_size
                    ) VALUES(?, ?, ?, ?, ?, 'image', '', 0)
                    """,
                    (post_id, page_index, encrypted_path, width, height),
                )
            for file_offset, (encrypted_path, display_name, byte_size) in enumerate(
                encrypted_files,
                start=len(encrypted_pages),
            ):
                connection.execute(
                    """
                    INSERT INTO pages(
                        post_id, page_index, encrypted_path, width, height,
                        media_type, display_name, byte_size
                    ) VALUES(?, ?, ?, NULL, NULL, 'pdf', ?, ?)
                    """,
                    (
                        post_id,
                        file_offset,
                        encrypted_path,
                        display_name,
                        byte_size,
                    ),
                )
            item_count = len(encrypted_pages) + len(encrypted_files)
            for target_order, (legacy_id, target_id, target_name, target_type) in enumerate(targets):
                if not force_resend:
                    sent = connection.execute(
                        """
                        SELECT 1
                        FROM deliveries d
                        JOIN posts p ON p.id = d.post_id
                        WHERE p.planet_id = ? AND p.source_topic_id = ?
                          AND d.target_id = ? AND d.state = ?
                        LIMIT 1
                        """,
                        (
                            payload.planet_id,
                            payload.topic_id,
                            target_id,
                            DeliveryState.SENT,
                        ),
                    ).fetchone()
                    if sent:
                        continue
                for page_index in range(item_count):
                    connection.execute(
                        """
                        INSERT INTO deliveries(
                            post_id, target_group_id, target_name, target_order,
                            page_index, state, updated_at, target_id, target_type
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            post_id,
                            legacy_id,
                            target_name,
                            target_order,
                            page_index,
                            DeliveryState.PENDING,
                            now,
                            target_id,
                            target_type.value,
                        ),
                    )
            delivery_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE post_id = ?", (post_id,)
                ).fetchone()[0]
            )
            if delivery_count == 0:
                connection.execute(
                    "UPDATE posts SET state = ?, completed_at = ?, last_error = ? WHERE id = ?",
                    (PostState.COMPLETE, now, "所有目标均已发送，已按发送去重跳过", post_id),
                )
        return post_id

    def enqueue_manual_post(
        self,
        payload: PostPayload,
        queue_topic_id: str,
        encrypted_pages: Sequence[tuple[str, int, int]],
        *,
        encrypted_files: Sequence[tuple[str, str, int]] = (),
    ) -> int:
        if not queue_topic_id.startswith(f"{payload.topic_id}#manual#"):
            raise ValueError("手动发送队列标识无效")
        post_id = self.enqueue_post(
            payload,
            encrypted_pages,
            queue_topic_id=queue_topic_id,
            encrypted_files=encrypted_files,
            force_resend=True,
        )
        known = [str(value) for value in self.get_setting("known_topic_ids", [])]
        if payload.topic_id not in known:
            self.set_setting("known_topic_ids", (known + [payload.topic_id])[-500:])
        return post_id

    def was_topic_sent(self, topic_id: str) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM posts
                WHERE state = ? AND (topic_id = ? OR topic_id LIKE ?)
                LIMIT 1
                """,
                (PostState.COMPLETE, topic_id, f"{topic_id}#manual#%"),
            ).fetchone()
        return row is not None

    def cancel_post(self, post_id: int, reason: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE deliveries SET state = ?, error = ?, updated_at = ?
                WHERE post_id = ? AND state NOT IN (?, ?)
                """,
                (
                    DeliveryState.CANCELLED,
                    reason,
                    utc_now_iso(),
                    post_id,
                    DeliveryState.SENT,
                    DeliveryState.CANCELLED,
                ),
            )
            connection.execute(
                "UPDATE posts SET state = ?, last_error = ? WHERE id = ?",
                (PostState.CANCELLED, reason, post_id),
            )

    def enqueue_attention_post(self, payload: PostPayload, error: str) -> int:
        routes = self.enabled_routes_for_planet(payload.planet_id)
        legacy = [target for target in self.list_target_groups() if target.enabled]
        targets: list[tuple[int | None, str, str, TargetType]] = (
            [
                (None, route.target_id, route.target_name, route.target_type)
                for route in routes
            ]
            if routes
            else [
                (target.id, str(target.id), target.name, TargetType.GROUP)
                for target in legacy
            ]
        )
        if not targets:
            raise ValueError("至少需要一条已启用且已验证的转发规则")
        serialized = json.dumps(payload.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        encrypted_payload = self.protector.protect(serialized)
        fingerprint = hashlib.sha256(
            "\n".join((payload.owner_name, payload.published_at, payload.text)).encode("utf-8")
        ).hexdigest()
        now = utc_now_iso()
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT id FROM posts WHERE topic_id = ?", (payload.topic_id,)
            ).fetchone()
            if existing:
                return int(existing["id"])
            cursor = connection.execute(
                """
                INSERT INTO posts(
                    topic_id, planet_id, owner_id, published_at, content_hash,
                    payload, state, discovered_at, last_error, source_topic_id
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.topic_id,
                    payload.planet_id,
                    payload.owner_id,
                    payload.published_at,
                    fingerprint,
                    encrypted_payload,
                    PostState.NEEDS_ATTENTION,
                    now,
                    error,
                    payload.topic_id,
                ),
            )
            post_id = int(cursor.lastrowid)
            for target_order, (legacy_id, target_id, target_name, target_type) in enumerate(targets):
                connection.execute(
                    """
                    INSERT INTO deliveries(
                        post_id, target_group_id, target_name, target_order,
                        page_index, state, error, updated_at, target_id, target_type
                    ) VALUES(?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        post_id,
                        legacy_id,
                        target_name,
                        target_order,
                        DeliveryState.FAILED,
                        error,
                        now,
                        target_id,
                        target_type.value,
                    ),
                )
        return post_id

    def has_topic(self, topic_id: str) -> bool:
        with self.connect() as connection:
            return connection.execute(
                "SELECT 1 FROM posts WHERE topic_id = ? LIMIT 1", (topic_id,)
            ).fetchone() is not None

    def get_post_payload(self, post_id: int) -> PostPayload:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT COALESCE(s.payload, p.payload) AS payload
                FROM posts p
                LEFT JOIN content_snapshots s ON s.id = p.snapshot_id
                WHERE p.id = ?
                """,
                (post_id,),
            ).fetchone()
        if row is None:
            raise KeyError(post_id)
        decrypted = self.protector.unprotect(row["payload"])
        return PostPayload.from_dict(json.loads(decrypted.decode("utf-8")))

    def get_post_content_snapshot(self, post_id: int) -> ContentSnapshot:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT snapshot_id FROM posts WHERE id = ?", (post_id,)
            ).fetchone()
        if row is None:
            raise KeyError(post_id)
        snapshot_id = row["snapshot_id"]
        if snapshot_id is None:
            raise ValueError("发送记录尚未关联内容快照")
        return self.get_content_snapshot(int(snapshot_id))

    def get_post_state(self, post_id: int) -> PostState:
        with self.connect() as connection:
            row = connection.execute("SELECT state FROM posts WHERE id = ?", (post_id,)).fetchone()
        if row is None:
            raise KeyError(post_id)
        return PostState(row["state"])

    def page_path(self, post_id: int, page_index: int) -> Path:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT encrypted_path FROM pages WHERE post_id = ? AND page_index = ?",
                (post_id, page_index),
            ).fetchone()
        if row is None:
            raise KeyError((post_id, page_index))
        return Path(row["encrypted_path"])

    def page_asset(self, post_id: int, page_index: int) -> StoredPostAsset:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT encrypted_path, media_type, display_name, byte_size
                FROM pages WHERE post_id = ? AND page_index = ?
                """,
                (post_id, page_index),
            ).fetchone()
        if row is None:
            raise KeyError((post_id, page_index))
        return StoredPostAsset(
            encrypted_path=Path(row["encrypted_path"]),
            media_type=str(row["media_type"] or "image"),
            display_name=str(row["display_name"] or ""),
            byte_size=int(row["byte_size"] or 0),
        )

    def next_pending_delivery(self, post_id: int | None = None) -> Delivery | None:
        post_filter = "" if post_id is None else " AND d.post_id = ?"
        parameters: tuple[Any, ...] = (
            DeliveryState.PENDING,
            PostState.PENDING,
            PostState.SENDING,
        )
        if post_id is not None:
            parameters += (post_id,)
        with self.connect() as connection:
            row = connection.execute(
                f"""
                SELECT d.*, p.topic_id
                FROM deliveries d
                JOIN posts p ON p.id = d.post_id
                WHERE d.state = ? AND p.state IN (?, ?)
                {post_filter}
                ORDER BY p.published_at, p.id, d.target_order, d.page_index
                LIMIT 1
                """,
                parameters,
            ).fetchone()
        return None if row is None else self._delivery_from_row(row)

    def has_uncertain_delivery(self) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM deliveries WHERE state = ?
                UNION ALL
                SELECT 1 FROM test_send_sessions WHERE state = ?
                LIMIT 1
                """,
                (DeliveryState.UNCERTAIN, SendSessionState.UNCERTAIN),
            ).fetchone()
        return row is not None

    def unresolved_real_delivery(self) -> Delivery | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT d.*, p.topic_id
                FROM deliveries d
                JOIN posts p ON p.id = d.post_id
                WHERE d.state = ?
                ORDER BY d.updated_at, d.id
                LIMIT 1
                """,
                (DeliveryState.UNCERTAIN,),
            ).fetchone()
        return None if row is None else self._delivery_from_row(row)

    def recover_interrupted_deliveries(self) -> int:
        """Turn crash-interrupted sends into persistent manual checkpoints."""
        now = utc_now_iso()
        detail = "应用在发送过程中退出，发送结果待确认"
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT id, post_id FROM deliveries WHERE state = ?",
                (DeliveryState.SENDING,),
            ).fetchall()
            if not rows:
                return 0
            connection.execute(
                """
                UPDATE deliveries SET state = ?, error = ?, updated_at = ?
                WHERE state = ?
                """,
                (DeliveryState.UNCERTAIN, detail, now, DeliveryState.SENDING),
            )
            for post_id in {int(row["post_id"]) for row in rows}:
                connection.execute(
                    "UPDATE posts SET state = ?, last_error = ? WHERE id = ?",
                    (PostState.NEEDS_ATTENTION, detail, post_id),
                )
        return len(rows)

    def create_test_send_session(self, asset_path: Path) -> TestSendSession:
        now = utc_now_iso()
        active_states = (
            SendSessionState.PENDING,
            SendSessionState.SENDING,
            SendSessionState.PAUSED,
            SendSessionState.UNCERTAIN,
        )
        with self.transaction() as connection:
            placeholders = ",".join("?" for _ in active_states)
            active = connection.execute(
                f"SELECT 1 FROM test_send_sessions WHERE state IN ({placeholders}) LIMIT 1",
                active_states,
            ).fetchone()
            if active:
                raise ValueError("当前已有测试发送会话")
            cursor = connection.execute(
                """
                INSERT INTO test_send_sessions(kind, state, asset_path, detail, created_at, updated_at)
                VALUES(?, ?, ?, '', ?, ?)
                """,
                (
                    SendSessionKind.TEST,
                    SendSessionState.PENDING,
                    str(asset_path),
                    now,
                    now,
                ),
            )
            session_id = int(cursor.lastrowid)
            row = connection.execute(
                "SELECT * FROM test_send_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return self._test_send_session_from_row(row)

    def active_test_send_session(self) -> TestSendSession | None:
        states = (
            SendSessionState.PENDING,
            SendSessionState.SENDING,
            SendSessionState.PAUSED,
            SendSessionState.UNCERTAIN,
        )
        placeholders = ",".join("?" for _ in states)
        with self.connect() as connection:
            row = connection.execute(
                f"""
                SELECT * FROM test_send_sessions
                WHERE state IN ({placeholders}) ORDER BY id DESC LIMIT 1
                """,
                states,
            ).fetchone()
        return None if row is None else self._test_send_session_from_row(row)

    def begin_test_send_session(self, session_id: int) -> TestSendSession:
        with self.transaction() as connection:
            row = self._test_send_session_row(connection, session_id)
            if row["state"] not in (SendSessionState.PENDING, SendSessionState.PAUSED):
                raise ValueError("只有待发送或已暂停的测试发送会话可以开始")
            now = utc_now_iso()
            connection.execute(
                "UPDATE test_send_sessions SET state = ?, detail = '', updated_at = ? WHERE id = ?",
                (SendSessionState.SENDING, now, session_id),
            )
            values = dict(row)
            values.update(state=SendSessionState.SENDING, detail="", updated_at=now)
        return self._test_send_session_from_mapping(values)

    def finish_test_send_session(
        self, session_id: int, outcome: SendOutcome, detail: str = ""
    ) -> None:
        with self.transaction() as connection:
            row = self._test_send_session_row(connection, session_id)
            target = transition_send_session(SendSessionState(str(row["state"])), outcome)
            connection.execute(
                "UPDATE test_send_sessions SET state = ?, detail = ?, updated_at = ? WHERE id = ?",
                (target, detail, utc_now_iso(), session_id),
            )

    def cancel_test_send_session(self, session_id: int) -> None:
        with self.transaction() as connection:
            row = self._test_send_session_row(connection, session_id)
            if row["state"] not in (SendSessionState.PENDING, SendSessionState.PAUSED):
                raise ValueError("当前测试发送会话不能取消")
            connection.execute(
                "UPDATE test_send_sessions SET state = ?, detail = '', updated_at = ? WHERE id = ?",
                (SendSessionState.CANCELLED, utc_now_iso(), session_id),
            )

    def resolve_test_send_session(self, session_id: int, *, was_sent: bool) -> None:
        target = SendSessionState.COMPLETE if was_sent else SendSessionState.PENDING
        with self.transaction() as connection:
            row = self._test_send_session_row(connection, session_id)
            if row["state"] != SendSessionState.UNCERTAIN:
                raise ValueError("该测试发送不是发送结果待确认状态")
            connection.execute(
                "UPDATE test_send_sessions SET state = ?, detail = '', updated_at = ? WHERE id = ?",
                (target, utc_now_iso(), session_id),
            )

    def recover_interrupted_test_send_sessions(self) -> int:
        detail = "应用在测试发送过程中退出，发送结果待确认"
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT id FROM test_send_sessions WHERE state = ?",
                (SendSessionState.SENDING,),
            ).fetchall()
            if rows:
                connection.execute(
                    """
                    UPDATE test_send_sessions SET state = ?, detail = ?, updated_at = ?
                    WHERE state = ?
                    """,
                    (
                        SendSessionState.UNCERTAIN,
                        detail,
                        utc_now_iso(),
                        SendSessionState.SENDING,
                    ),
                )
        return len(rows)

    def begin_delivery(self, delivery_id: int) -> Delivery:
        now = utc_now_iso()
        with self.transaction() as connection:
            row = connection.execute(
                """
                SELECT d.*, p.topic_id FROM deliveries d
                JOIN posts p ON p.id = d.post_id WHERE d.id = ?
                """,
                (delivery_id,),
            ).fetchone()
            if row is None:
                raise KeyError(delivery_id)
            if row["state"] != DeliveryState.PENDING:
                raise ValueError("只有待发送项目可以开始")
            connection.execute(
                "UPDATE deliveries SET state = ?, error = NULL, updated_at = ? WHERE id = ?",
                (DeliveryState.SENDING, now, delivery_id),
            )
            connection.execute(
                "UPDATE posts SET state = ?, last_error = NULL WHERE id = ?",
                (PostState.SENDING, row["post_id"]),
            )
            values = dict(row)
            values["state"] = DeliveryState.SENDING
            values["updated_at"] = now
        return self._delivery_from_mapping(values)

    def mark_delivery_sent(self, delivery_id: int) -> None:
        with self.transaction() as connection:
            row = self._delivery_row(connection, delivery_id)
            if row["state"] != DeliveryState.SENDING:
                raise ValueError("只有发送中的项目可以确认成功")
            connection.execute(
                "UPDATE deliveries SET state = ?, error = NULL, updated_at = ? WHERE id = ?",
                (DeliveryState.SENT, utc_now_iso(), delivery_id),
            )
            self._refresh_post_state(connection, row["post_id"])

    def record_delivery_retry_count(self, delivery_id: int, retry_count: int) -> None:
        if retry_count < 0:
            raise ValueError("重试次数不能为负数")
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE deliveries
                SET retry_count = ?, failure_indicator_count = ?, updated_at = ?
                WHERE id = ?
                """,
                (int(retry_count), int(retry_count), utc_now_iso(), int(delivery_id)),
            )

    def mark_delivery_failed(self, delivery_id: int, error: str, uncertain: bool = False) -> None:
        state = DeliveryState.UNCERTAIN if uncertain else DeliveryState.FAILED
        with self.transaction() as connection:
            row = self._delivery_row(connection, delivery_id)
            if row["state"] != DeliveryState.SENDING:
                raise ValueError("只有发送中的项目可以标记失败")
            connection.execute(
                "UPDATE deliveries SET state = ?, error = ?, updated_at = ? WHERE id = ?",
                (state, error, utc_now_iso(), delivery_id),
            )
            connection.execute(
                "UPDATE posts SET state = ?, last_error = ? WHERE id = ?",
                (PostState.NEEDS_ATTENTION, error, row["post_id"]),
            )

    def pause_delivery_for_user_input(self, delivery_id: int, uncertain: bool) -> None:
        with self.transaction() as connection:
            row = self._delivery_row(connection, delivery_id)
            if row["state"] != DeliveryState.SENDING:
                raise ValueError("只有发送中的项目可以因用户操作暂停")
            delivery_state = DeliveryState.UNCERTAIN if uncertain else DeliveryState.PENDING
            post_state = PostState.NEEDS_ATTENTION if uncertain else PostState.PAUSED
            message = "发送结果待确认" if uncertain else "检测到用户操作，发送已暂停"
            connection.execute(
                "UPDATE deliveries SET state = ?, error = ?, updated_at = ? WHERE id = ?",
                (delivery_state, message, utc_now_iso(), delivery_id),
            )
            connection.execute(
                "UPDATE posts SET state = ?, last_error = ? WHERE id = ?",
                (post_state, message, row["post_id"]),
            )

    def pause_before_send(self, post_id: int, reason: str = "用户正在操作电脑") -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE posts SET state = ?, last_error = ? WHERE id = ? AND state != ?",
                (PostState.PAUSED, reason, post_id, PostState.COMPLETE),
            )

    def resume_post(self, post_id: int) -> None:
        with self.transaction() as connection:
            uncertain = connection.execute(
                "SELECT 1 FROM deliveries WHERE post_id = ? AND state = ? LIMIT 1",
                (post_id, DeliveryState.UNCERTAIN),
            ).fetchone()
            if uncertain:
                raise ValueError("存在发送结果待确认项目，不能直接继续")
            connection.execute(
                "UPDATE deliveries SET state = ?, error = NULL, updated_at = ? WHERE post_id = ? AND state = ?",
                (DeliveryState.PENDING, utc_now_iso(), post_id, DeliveryState.FAILED),
            )
            connection.execute(
                "UPDATE posts SET state = ?, last_error = NULL WHERE id = ? AND state != ?",
                (PostState.PENDING, post_id, PostState.COMPLETE),
            )

    def resolve_uncertain(self, delivery_id: int, was_sent: bool) -> None:
        target_state = DeliveryState.SENT if was_sent else DeliveryState.PENDING
        with self.transaction() as connection:
            row = self._delivery_row(connection, delivery_id)
            if row["state"] != DeliveryState.UNCERTAIN:
                raise ValueError("该项目不是发送结果待确认状态")
            connection.execute(
                "UPDATE deliveries SET state = ?, error = NULL, updated_at = ? WHERE id = ?",
                (target_state, utc_now_iso(), delivery_id),
            )
            self._refresh_post_state(connection, row["post_id"])

    def count_pending_for_target(self, target_id: int) -> int:
        with self.connect() as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE target_group_id = ? AND state NOT IN (?, ?)",
                    (target_id, DeliveryState.SENT, DeliveryState.CANCELLED),
                ).fetchone()[0]
            )

    def delivery_states(self, post_id: int) -> list[Delivery]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT d.*, p.topic_id FROM deliveries d
                JOIN posts p ON p.id = d.post_id
                WHERE d.post_id = ? ORDER BY d.target_order, d.page_index
                """,
                (post_id,),
            ).fetchall()
        return [self._delivery_from_row(row) for row in rows]

    def post_page_paths(self, post_id: int) -> list[Path]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT encrypted_path FROM pages WHERE post_id = ? ORDER BY page_index",
                (post_id,),
            ).fetchall()
        return [Path(row["encrypted_path"]) for row in rows]

    def post_assets(self, post_id: int) -> list[StoredPostAsset]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT encrypted_path, media_type, display_name, byte_size
                FROM pages WHERE post_id = ? ORDER BY page_index
                """,
                (post_id,),
            ).fetchall()
        return [
            StoredPostAsset(
                encrypted_path=Path(row["encrypted_path"]),
                media_type=str(row["media_type"] or "image"),
                display_name=str(row["display_name"] or ""),
                byte_size=int(row["byte_size"] or 0),
            )
            for row in rows
        ]

    def list_post_records(
        self,
        states: Sequence[PostState] | None = None,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if limit < 1:
            return []
        parameters: list[Any] = []
        state_filter = ""
        if states:
            placeholders = ",".join("?" for _ in states)
            state_filter = f"WHERE state IN ({placeholders})"
            parameters.extend(str(state) for state in states)
        parameters.append(limit)
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT id, topic_id, published_at, state,
                       COALESCE(last_error, '') AS error,
                       planet_id, owner_id, eligible_at, fetched_at, source_topic_id
                FROM posts
                {state_filter}
                ORDER BY id DESC
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return [dict(row) for row in rows]

    def dashboard_health(self) -> dict[str, Any]:
        with self.connect() as connection:
            state_counts = {
                str(row["state"]): int(row["count"])
                for row in connection.execute(
                    "SELECT state, COUNT(*) AS count FROM posts GROUP BY state"
                ).fetchall()
            }
            recent_sent = connection.execute(
                "SELECT MAX(updated_at) AS value FROM deliveries WHERE state = ?",
                (DeliveryState.SENT,),
            ).fetchone()["value"]
        pending = sum(
            state_counts.get(state.value, 0)
            for state in (PostState.PENDING, PostState.SENDING, PostState.PAUSED)
        )
        return {
            "pending": pending,
            "needs_attention": state_counts.get(PostState.NEEDS_ATTENTION.value, 0),
            "recent_sent_at": str(recent_sent or ""),
        }

    def completed_posts_for_cleanup(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT p.id, p.completed_at, pg.encrypted_path
                FROM posts p
                LEFT JOIN pages pg ON pg.post_id = p.id
                WHERE p.state = ?
                ORDER BY p.completed_at, p.id, pg.page_index
                """,
                (PostState.COMPLETE,),
            ).fetchall()
        grouped: dict[int, dict[str, Any]] = {}
        for row in rows:
            item = grouped.setdefault(
                int(row["id"]),
                {"post_id": int(row["id"]), "completed_at": str(row["completed_at"] or ""), "paths": []},
            )
            if row["encrypted_path"]:
                item["paths"].append(Path(row["encrypted_path"]))
        return list(grouped.values())

    def delete_completed_posts(self, post_ids: Sequence[int]) -> int:
        unique_ids = sorted({int(value) for value in post_ids})
        if not unique_ids:
            return 0
        placeholders = ",".join("?" for _ in unique_ids)
        with self.transaction() as connection:
            count = connection.execute(
                f"SELECT COUNT(*) FROM posts WHERE state = ? AND id IN ({placeholders})",
                (PostState.COMPLETE, *unique_ids),
            ).fetchone()[0]
            connection.execute(
                f"DELETE FROM posts WHERE state = ? AND id IN ({placeholders})",
                (PostState.COMPLETE, *unique_ids),
            )
        return int(count)

    def _delivery_row(self, connection: sqlite3.Connection, delivery_id: int) -> sqlite3.Row:
        row = connection.execute("SELECT * FROM deliveries WHERE id = ?", (delivery_id,)).fetchone()
        if row is None:
            raise KeyError(delivery_id)
        return row

    @staticmethod
    def _test_send_session_row(
        connection: sqlite3.Connection, session_id: int
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM test_send_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise KeyError(session_id)
        return row

    @staticmethod
    def _test_send_session_from_row(row: sqlite3.Row) -> TestSendSession:
        return Storage._test_send_session_from_mapping(dict(row))

    @staticmethod
    def _test_send_session_from_mapping(row: dict[str, Any]) -> TestSendSession:
        return TestSendSession(
            id=int(row["id"]),
            kind=SendSessionKind(str(row["kind"])),
            state=SendSessionState(str(row["state"])),
            asset_path=Path(str(row["asset_path"])),
            detail=str(row["detail"] or ""),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def _refresh_all_post_states(self, connection: sqlite3.Connection) -> None:
        for row in connection.execute("SELECT id FROM posts"):
            self._refresh_post_state(connection, row["id"])

    def _refresh_post_state(self, connection: sqlite3.Connection, post_id: int) -> None:
        states = [
            row[0]
            for row in connection.execute(
                "SELECT state FROM deliveries WHERE post_id = ?", (post_id,)
            ).fetchall()
        ]
        if states and all(state in (DeliveryState.SENT, DeliveryState.CANCELLED) for state in states):
            connection.execute(
                "UPDATE posts SET state = ?, completed_at = ?, last_error = NULL WHERE id = ?",
                (PostState.COMPLETE, utc_now_iso(), post_id),
            )
        elif DeliveryState.UNCERTAIN in states or DeliveryState.FAILED in states:
            connection.execute(
                "UPDATE posts SET state = ? WHERE id = ?", (PostState.NEEDS_ATTENTION, post_id)
            )
        elif DeliveryState.SENDING in states:
            connection.execute(
                "UPDATE posts SET state = ? WHERE id = ?", (PostState.SENDING, post_id)
            )
        else:
            connection.execute(
                "UPDATE posts SET state = ?, completed_at = NULL WHERE id = ?",
                (PostState.PENDING, post_id),
            )

    @staticmethod
    def _delivery_from_row(row: sqlite3.Row) -> Delivery:
        return Storage._delivery_from_mapping(dict(row))

    @staticmethod
    def _delivery_from_mapping(row: dict[str, Any]) -> Delivery:
        return Delivery(
            id=int(row["id"]),
            post_id=int(row["post_id"]),
            topic_id=str(row["topic_id"]),
            target_group_id=None if row["target_group_id"] is None else int(row["target_group_id"]),
            target_name=str(row["target_name"]),
            target_order=int(row["target_order"]),
            page_index=int(row["page_index"]),
            state=DeliveryState(row["state"]),
            error=row["error"],
            updated_at=str(row["updated_at"]),
            target_id=str(row.get("target_id", "") or row.get("target_group_id", "") or ""),
            target_type=TargetType(str(row.get("target_type", TargetType.GROUP.value))),
            retry_count=int(row.get("retry_count", 0) or 0),
        )
