from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from xingqiu_forwarder.models import (
    DeliveryState,
    PostPayload,
    PostState,
    SendOutcome,
    SendSessionKind,
    SendSessionState,
)
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.send_session import SendSessionStore
from xingqiu_forwarder.send_state import transition_send_session
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.version import DATA_SCHEMA_VERSION


def payload(topic_id: str) -> PostPayload:
    return PostPayload(
        topic_id=topic_id,
        planet_id="planet-1",
        planet_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        published_at="2026-07-29T12:00:00+08:00",
        text="正文",
    )


def queued_storage(database: Path) -> tuple[Storage, int, int]:
    storage = Storage(database, PlaintextProtector())
    storage.add_target_group("群一")
    first = storage.enqueue_post(payload("topic-1"), [("records/one.bin", 1080, 1200)])
    second = storage.enqueue_post(payload("topic-2"), [("records/two.bin", 1080, 1200)])
    return storage, first, second


def test_restart_recovers_in_flight_send_as_uncertain_and_blocks_all_real_sends(
    tmp_path: Path,
) -> None:
    database = tmp_path / "state.db"
    storage, first_post_id, second_post_id = queued_storage(database)
    sessions = SendSessionStore(storage)
    delivery = sessions.next_real_delivery(first_post_id)
    assert delivery is not None
    sessions.begin_real_delivery(delivery.id)

    reopened = Storage(database, PlaintextProtector())
    recovered = SendSessionStore(reopened)
    recovered.recover_after_restart()

    first_state = reopened.delivery_states(first_post_id)[0]
    assert first_state.state is DeliveryState.UNCERTAIN
    assert reopened.get_post_state(first_post_id) is PostState.NEEDS_ATTENTION
    assert recovered.has_unresolved_send is True
    assert recovered.next_real_delivery(second_post_id) is None


def test_resolving_uncertain_send_releases_global_block(tmp_path: Path) -> None:
    storage, first_post_id, second_post_id = queued_storage(tmp_path / "state.db")
    sessions = SendSessionStore(storage)
    first = sessions.next_real_delivery(first_post_id)
    assert first is not None
    sessions.begin_real_delivery(first.id)
    sessions.finish_real_delivery(first.id, SendOutcome.UNCERTAIN, "微信结果无法确认")

    assert sessions.next_real_delivery(second_post_id) is None

    sessions.resolve_real_delivery(first.id, was_sent=True)

    assert sessions.has_unresolved_send is False
    assert sessions.next_real_delivery(second_post_id) is not None


def test_test_send_uses_persistent_session_state_without_becoming_a_delivery(
    tmp_path: Path,
) -> None:
    database = tmp_path / "state.db"
    storage, _first_post_id, second_post_id = queued_storage(database)
    sessions = SendSessionStore(storage)
    created = sessions.create_test_session(tmp_path / "wechat-test-card.png")
    sessions.begin_test_session(created.id)

    reopened = Storage(database, PlaintextProtector())
    recovered = SendSessionStore(reopened)
    recovered.recover_after_restart()
    active = recovered.active_test_session()

    assert active is not None
    assert active.kind is SendSessionKind.TEST
    assert active.state is SendSessionState.UNCERTAIN
    assert recovered.has_unresolved_send is True
    assert recovered.next_real_delivery(second_post_id) is None
    assert reopened.delivery_states(second_post_id)[0].state is DeliveryState.PENDING

    recovered.resolve_test_session(active.id, was_sent=True)

    assert recovered.active_test_session() is None
    assert recovered.has_unresolved_send is False
    assert recovered.next_real_delivery(second_post_id) is not None


def test_pending_test_send_blocks_real_send_until_cancelled(tmp_path: Path) -> None:
    storage, _first_post_id, second_post_id = queued_storage(tmp_path / "state.db")
    sessions = SendSessionStore(storage)
    test_session = sessions.create_test_session(tmp_path / "wechat-test-card.png")

    assert sessions.next_real_delivery(second_post_id) is None

    sessions.cancel_test_session(test_session.id)

    assert sessions.next_real_delivery(second_post_id) is not None


def test_schema_upgrade_preserves_existing_send_records(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    storage, first_post_id, _second_post_id = queued_storage(database)
    with storage.connect() as connection:
        connection.execute("DROP TABLE test_send_sessions")
        connection.execute(
            "UPDATE metadata SET value = '4' WHERE key = 'schema_version'"
        )

    upgraded = Storage(database, PlaintextProtector())

    assert upgraded.get_post_payload(first_post_id).topic_id == "topic-1"
    assert upgraded.delivery_states(first_post_id)[0].state is DeliveryState.PENDING
    with upgraded.connect() as connection:
        version = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()[0]
        session_table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'test_send_sessions'"
        ).fetchone()
    assert version == str(DATA_SCHEMA_VERSION)
    assert session_table is not None


def test_schema_upgrade_rolls_back_all_changes_when_a_migration_step_fails(
    tmp_path: Path,
) -> None:
    database = tmp_path / "state.db"
    storage, _first_post_id, _second_post_id = queued_storage(database)
    with storage.connect() as connection:
        connection.execute("DROP TABLE test_send_sessions")
        connection.execute("UPDATE metadata SET value = '4' WHERE key = 'schema_version'")

    class FailingMigrationStorage(Storage):
        def _migrate_legacy_routes(self, connection) -> None:
            raise RuntimeError("migration failed")

    with pytest.raises(RuntimeError, match="migration failed"):
        FailingMigrationStorage(database, PlaintextProtector())

    with sqlite3.connect(database) as connection:
        version = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()[0]
        session_table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'test_send_sessions'"
        ).fetchone()
    assert version == "4"
    assert session_table is None


def test_real_and_test_sends_share_the_same_transition_rules() -> None:
    assert transition_send_session(
        SendSessionState.SENDING, SendOutcome.SENT
    ) is SendSessionState.COMPLETE
    assert transition_send_session(
        SendSessionState.SENDING, SendOutcome.UNCERTAIN
    ) is SendSessionState.UNCERTAIN
