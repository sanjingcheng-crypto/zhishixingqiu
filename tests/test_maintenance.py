from __future__ import annotations

from datetime import datetime, timezone

from xingqiu_forwarder.maintenance import apply_cleanup, plan_cleanup
from xingqiu_forwarder.models import PostPayload
from xingqiu_forwarder.paths import AppPaths
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage


def _paths(tmp_path):
    value = AppPaths(
        tmp_path,
        tmp_path / "state.db",
        tmp_path / "logs",
        tmp_path / "records",
        tmp_path / "browser",
        tmp_path / "temp",
        tmp_path / "diagnostics",
    )
    value.ensure()
    return value


def test_cleanup_only_deletes_old_completed_posts(tmp_path) -> None:
    paths = _paths(tmp_path)
    storage = Storage(paths.database, PlaintextProtector())
    storage.add_target_group("群一")
    old_file = paths.records / "old" / "page.dpapi"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"old")
    old_id = storage.enqueue_post(
        PostPayload("old", "p", "星球", "o", "星主", "2026-01-01", "旧正文"),
        [(str(old_file), 1080, 1000)],
    )
    delivery = storage.next_pending_delivery()
    storage.begin_delivery(delivery.id)
    storage.mark_delivery_sent(delivery.id)
    with storage.connect() as connection:
        connection.execute(
            "UPDATE posts SET completed_at = ? WHERE id = ?",
            ("2026-01-01T00:00:00+00:00", old_id),
        )

    pending_file = paths.records / "pending" / "page.dpapi"
    pending_file.parent.mkdir(parents=True)
    pending_file.write_bytes(b"pending")
    pending_id = storage.enqueue_post(
        PostPayload("pending", "p", "星球", "o", "星主", "2026-01-02", "待发送"),
        [(str(pending_file), 1080, 1000)],
    )

    plan = plan_cleanup(storage, paths, now=datetime(2026, 7, 29, tzinfo=timezone.utc))
    assert plan.post_ids == (old_id,)
    assert apply_cleanup(storage, paths, plan) == 1
    assert not old_file.exists()
    assert pending_file.exists()
    assert storage.get_post_payload(pending_id).text == "待发送"
