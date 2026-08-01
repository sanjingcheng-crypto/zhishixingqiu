from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from xingqiu_forwarder.models import DeliveryState, PostPayload, PostState
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.ui.overlay import SendOverlay
from xingqiu_forwarder.ui.send_controller import SendController
from xingqiu_forwarder.sender import SendResult


def test_confirming_manual_wechat_retry_resolves_uncertain_delivery(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    storage.add_target_group("群一")
    post_id = storage.enqueue_post(
        PostPayload(
            topic_id="topic-1",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="正文",
        ),
        [("records/page.bin", 1080, 1200)],
    )
    delivery = storage.next_pending_delivery(post_id)
    assert delivery is not None
    storage.begin_delivery(delivery.id)
    storage.mark_delivery_failed(delivery.id, "微信显示红色叹号", uncertain=True)
    input_monitor = Mock()
    input_monitor.token.return_value = 7
    context = SimpleNamespace(storage=storage, input_monitor=input_monitor)
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)
    controller.current_post_id = post_id
    controller.current_uncertain_delivery_id = delivery.id

    controller._continue()

    assert storage.get_post_state(post_id) is PostState.COMPLETE
    assert controller.current_uncertain_delivery_id is None
    assert controller.current_post_id is None
    assert overlay.title.text() == "发送完成"


def test_record_recovery_can_mark_uncertain_delivery_for_retry(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    storage.add_target_group("群一")
    post_id = storage.enqueue_post(
        PostPayload(
            topic_id="topic-1",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="正文",
        ),
        [(str(tmp_path / "records" / "page.bin"), 1080, 1200)],
    )
    delivery = storage.next_pending_delivery(post_id)
    assert delivery is not None
    storage.begin_delivery(delivery.id)
    storage.mark_delivery_failed(delivery.id, "发送结果待确认", uncertain=True)
    input_monitor = Mock()
    input_monitor.token.return_value = 9
    context = SimpleNamespace(storage=storage, input_monitor=input_monitor)
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)

    controller.resolve_uncertain_from_record(
        post_id,
        delivery.id,
        was_sent=False,
    )

    assert storage.delivery_states(post_id)[0].state is DeliveryState.PENDING
    assert controller.current_post_id == post_id
    assert overlay.title.text() == "5 秒后继续"


def test_test_send_completion_requests_application_focus(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    context = SimpleNamespace(storage=storage, input_monitor=Mock())
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)
    focused = Mock()
    controller.focus_requested.connect(focused)

    controller._test_send_completed(SendResult("failed", detail="瞬时错误"))

    focused.assert_called_once_with()
    assert overlay.title.text() == "需要处理"

def test_send_completed_clears_post_id_on_paused(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    context = SimpleNamespace(storage=storage, input_monitor=Mock())
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)
    controller.current_post_id = 42

    controller._send_completed(SendResult("paused"))

    assert controller.current_post_id is None
    overlay.hide()
    assert not controller.is_busy()


def test_send_completed_clears_post_id_on_uncertain(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    context = SimpleNamespace(storage=storage, input_monitor=Mock())
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)
    controller.current_post_id = 42

    controller._send_completed(SendResult("uncertain"))

    assert controller.current_post_id is None
    overlay.hide()
    assert not controller.is_busy()


def test_send_completed_clears_post_id_on_failed(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    context = SimpleNamespace(storage=storage, input_monitor=Mock())
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)
    controller.current_post_id = 42

    controller._send_completed(SendResult("failed", detail="timeout"))

    assert controller.current_post_id is None
    overlay.hide()
    assert not controller.is_busy()
