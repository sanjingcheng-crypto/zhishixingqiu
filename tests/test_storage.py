from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from xingqiu_forwarder.models import DeliveryState, PostPayload, PostState
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage


def make_storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "state.db", PlaintextProtector())


def make_payload(topic_id: str = "topic-1") -> PostPayload:
    return PostPayload(
        topic_id=topic_id,
        planet_id="planet-1",
        planet_name="测试星球",
        owner_id="owner-1",
        owner_name="星主",
        published_at="2026-07-29T12:00:00+08:00",
        text="第一段\n第二段",
        source_url=f"https://wx.zsxq.com/group/planet-1/topic/{topic_id}",
    )


def test_content_snapshots_are_immutable_and_changed_content_creates_a_new_version(
    tmp_path: Path,
) -> None:
    storage = make_storage(tmp_path)
    original = make_payload()

    first = storage.save_content_snapshot(original)
    second = storage.save_content_snapshot(replace(original, text="编辑后的完整正文"))

    assert second.snapshot_id != first.snapshot_id
    assert storage.get_content_snapshot(first.snapshot_id).payload.text == original.text
    assert storage.get_content_snapshot(second.snapshot_id).payload.text == "编辑后的完整正文"


def test_queued_post_keeps_its_original_snapshot_after_topic_changes(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    original = make_payload()
    first = storage.save_content_snapshot(original)

    post_id = storage.enqueue_content_snapshot(
        first.snapshot_id,
        [("records/topic-1/page.bin", 1080, 2000)],
    )
    storage.save_content_snapshot(replace(original, text="后来编辑的正文"))

    assert storage.get_post_payload(post_id).text == original.text


def test_changed_topic_can_create_a_new_snapshot_and_send_session(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    original = make_payload()
    first_snapshot = storage.save_content_snapshot(original)
    first_post = storage.enqueue_content_snapshot(
        first_snapshot.snapshot_id,
        [("records/first.bin", 1080, 1200)],
        queue_topic_id="topic-1#snapshot#first",
        force_resend=True,
    )
    changed_snapshot = storage.save_content_snapshot(
        replace(original, text="重新获取后的完整正文")
    )
    changed_post = storage.enqueue_content_snapshot(
        changed_snapshot.snapshot_id,
        [("records/changed.bin", 1080, 1200)],
        queue_topic_id="topic-1#snapshot#changed",
        force_resend=True,
    )

    assert changed_post != first_post
    assert storage.get_post_content_snapshot(first_post).snapshot_id == first_snapshot.snapshot_id
    assert storage.get_post_content_snapshot(changed_post).snapshot_id == changed_snapshot.snapshot_id
    assert storage.get_post_payload(first_post).text == original.text
    assert storage.get_post_payload(changed_post).text == "重新获取后的完整正文"


def test_target_groups_are_unique_ordered_and_limited(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    first = storage.add_target_group("群一")
    second = storage.add_target_group("群二")

    with pytest.raises(ValueError, match="重复"):
        storage.add_target_group("群一")

    storage.reorder_target_groups([second.id, first.id])
    assert [item.name for item in storage.list_target_groups()] == ["群二", "群一"]

    for index in range(3, 11):
        storage.add_target_group(f"群{index}")
    with pytest.raises(ValueError, match="10"):
        storage.add_target_group("群十一")


def test_enqueue_snapshots_current_targets_only(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    storage.add_target_group("群二")

    post_id = storage.enqueue_post(
        make_payload(),
        [("records/topic-1/0.bin", 1080, 2000), ("records/topic-1/1.bin", 1080, 1800)],
    )
    storage.add_target_group("后来新增群")

    deliveries = storage.delivery_states(post_id)
    assert [(item.target_name, item.page_index) for item in deliveries] == [
        ("群一", 0),
        ("群一", 1),
        ("群二", 0),
        ("群二", 1),
    ]
    assert storage.get_post_payload(post_id) == make_payload()


def test_manual_enqueue_allows_confirmed_resend_and_preserves_source_topic(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    payload = make_payload()

    first_id = storage.enqueue_manual_post(
        payload,
        "topic-1#manual#first",
        [("records/manual-first.bin", 1080, 1200)],
    )
    delivery = storage.next_pending_delivery(first_id)
    assert delivery is not None
    storage.begin_delivery(delivery.id)
    storage.mark_delivery_sent(delivery.id)

    second_id = storage.enqueue_manual_post(
        payload,
        "topic-1#manual#second",
        [("records/manual-second.bin", 1080, 1200)],
    )

    assert second_id != first_id
    assert storage.get_post_payload(second_id).topic_id == "topic-1"
    assert storage.was_topic_sent("topic-1") is True
    assert storage.next_pending_delivery(second_id) is not None
    assert storage.get_setting("known_topic_ids") == ["topic-1"]


def test_manual_send_record_is_bound_to_a_persisted_content_snapshot(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    payload = make_payload()

    post_id = storage.enqueue_manual_post(
        payload,
        "topic-1#manual#snapshot",
        [("records/manual.bin", 1080, 1200)],
    )

    snapshot = storage.get_post_content_snapshot(post_id)
    assert snapshot.payload == payload


def test_failure_resumes_without_repeating_sent_pages(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    storage.add_target_group("群二")
    post_id = storage.enqueue_post(
        make_payload(),
        [("records/topic-1/0.bin", 1080, 2000), ("records/topic-1/1.bin", 1080, 1800)],
    )

    first = storage.next_pending_delivery()
    assert first is not None
    storage.begin_delivery(first.id)
    storage.mark_delivery_sent(first.id)

    second = storage.next_pending_delivery()
    assert second is not None and second.target_name == "群一" and second.page_index == 1
    storage.begin_delivery(second.id)
    storage.mark_delivery_failed(second.id, "微信窗口被用户操作")
    assert storage.get_post_state(post_id) is PostState.NEEDS_ATTENTION

    storage.resume_post(post_id)
    resumed = storage.next_pending_delivery()
    assert resumed is not None and resumed.id == second.id
    assert storage.delivery_states(post_id)[0].state is DeliveryState.SENT

    storage.begin_delivery(resumed.id)
    storage.mark_delivery_sent(resumed.id)
    while next_delivery := storage.next_pending_delivery():
        storage.begin_delivery(next_delivery.id)
        storage.mark_delivery_sent(next_delivery.id)

    assert storage.get_post_state(post_id) is PostState.COMPLETE
    assert all(item.state is DeliveryState.SENT for item in storage.delivery_states(post_id))


def test_uncertain_delivery_requires_explicit_resolution(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    post_id = storage.enqueue_post(make_payload(), [("records/topic-1/0.bin", 1080, 2000)])

    delivery = storage.next_pending_delivery()
    assert delivery is not None
    storage.begin_delivery(delivery.id)
    storage.mark_delivery_failed(delivery.id, "点击发送时检测到键鼠输入", uncertain=True)

    with pytest.raises(ValueError, match="待确认"):
        storage.resume_post(post_id)

    storage.resolve_uncertain(delivery.id, was_sent=True)
    assert storage.get_post_state(post_id) is PostState.COMPLETE


def test_removing_target_cancels_only_its_remaining_work(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    first = storage.add_target_group("群一")
    second = storage.add_target_group("群二")
    post_id = storage.enqueue_post(make_payload(), [("records/topic-1/0.bin", 1080, 2000)])

    cancelled = storage.remove_target_group(second.id)

    assert cancelled == 1
    states = storage.delivery_states(post_id)
    assert states[0].target_name == "群一" and states[0].state is DeliveryState.PENDING
    assert states[1].target_name == "群二" and states[1].state is DeliveryState.CANCELLED
    assert [target.id for target in storage.list_target_groups()] == [first.id]


def test_record_queries_and_dashboard_health_expose_recovery_state(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    page_path = tmp_path / "records" / "topic-1.bin"
    post_id = storage.enqueue_post(make_payload(), [(str(page_path), 1080, 2000)])
    delivery = storage.next_pending_delivery(post_id)
    assert delivery is not None
    storage.begin_delivery(delivery.id)
    storage.mark_delivery_failed(delivery.id, "发送结果待确认", uncertain=True)

    attention = storage.list_post_records((PostState.NEEDS_ATTENTION,))
    health = storage.dashboard_health()

    assert [item["id"] for item in attention] == [post_id]
    assert storage.post_page_paths(post_id) == [page_path]
    assert health["needs_attention"] == 1
    assert health["pending"] == 0


def test_replacing_target_config_preserves_queued_delivery_snapshot(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("旧群")
    post_id = storage.enqueue_post(
        make_payload(),
        [("records/topic-1/0.bin", 1080, 2000)],
    )

    storage.replace_target_groups(["新群二", "新群一"])

    assert [group.name for group in storage.list_target_groups()] == ["新群二", "新群一"]
    queued = storage.delivery_states(post_id)
    assert queued[0].target_name == "旧群"
    assert queued[0].target_group_id is None


def test_pdf_files_are_stored_as_ordered_delivery_assets(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    storage.add_target_group("群一")
    first = tmp_path / "records" / "one.pdf.dpapi"
    second = tmp_path / "records" / "two.pdf.dpapi"

    post_id = storage.enqueue_post(
        make_payload("pdf-topic"),
        [],
        encrypted_files=[
            (str(first), "报告一.pdf", 101),
            (str(second), "报告二.pdf", 202),
        ],
    )

    assets = storage.post_assets(post_id)
    assert [(item.media_type, item.display_name, item.byte_size) for item in assets] == [
        ("pdf", "报告一.pdf", 101),
        ("pdf", "报告二.pdf", 202),
    ]
    deliveries = storage.delivery_states(post_id)
    assert [item.page_index for item in deliveries] == [0, 1]
