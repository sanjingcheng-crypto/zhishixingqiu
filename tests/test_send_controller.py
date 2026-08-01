from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import Qt

from xingqiu_forwarder.models import DeliveryState, PostPayload, PostState, SendOutcome
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.ui.overlay import SendOverlay
from xingqiu_forwarder.ui.send_controller import SendController
from xingqiu_forwarder.send_session import SendSessionStore


def test_record_recovery_can_confirm_uncertain_delivery_as_sent(qtbot, tmp_path) -> None:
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

    controller.resolve_uncertain_from_record(post_id, delivery.id, was_sent=True)

    assert storage.get_post_state(post_id) is PostState.COMPLETE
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


def test_controller_start_restores_persisted_uncertain_send(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    storage.add_target_group("群一")
    post_id = storage.enqueue_post(
        PostPayload(
            topic_id="topic-restore",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="正文",
        ),
        [("records/page.bin", 1080, 1200)],
    )
    sessions = SendSessionStore(storage)
    delivery = sessions.next_real_delivery(post_id)
    assert delivery is not None
    sessions.begin_real_delivery(delivery.id)
    sessions.finish_real_delivery(delivery.id, SendOutcome.UNCERTAIN, "发送结果待确认")
    input_monitor = Mock()
    context = SimpleNamespace(storage=storage, input_monitor=input_monitor)
    overlay = SendOverlay()
    qtbot.addWidget(overlay)

    controller = SendController(context, overlay)
    controller.start()

    assert overlay.title.text() == "发送待确认"
    assert controller.is_busy()
    input_monitor.start.assert_called_once_with()
    controller.stop()


def test_request_test_send_creates_a_persistent_test_session(qtbot, tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    storage.set_setting("planet_name", "测试星球")
    paths = SimpleNamespace(temporary=tmp_path)
    input_monitor = Mock()
    input_monitor.token.return_value = 3
    context = SimpleNamespace(storage=storage, input_monitor=input_monitor, paths=paths)
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)

    controller.request_test_send()

    persisted = SendSessionStore(storage).active_test_session()
    assert persisted is not None
    assert persisted.asset_path == tmp_path / "wechat-test-card.png"
    assert controller.is_busy()


def test_user_can_confirm_uncertain_test_send_was_not_sent_and_retry(
    qtbot, tmp_path
) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    sessions = SendSessionStore(storage)
    asset = tmp_path / "wechat-test-card.png"
    asset.write_bytes(b"test-card")
    test_session = sessions.create_test_session(asset)
    sessions.begin_test_session(test_session.id)
    sessions.finish_test_session(
        test_session.id, SendOutcome.UNCERTAIN, "测试发送结果待确认"
    )
    input_monitor = Mock()
    input_monitor.token.return_value = 11
    context = SimpleNamespace(storage=storage, input_monitor=input_monitor)
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    controller = SendController(context, overlay)
    controller.start()

    qtbot.mouseClick(overlay.retry_button, Qt.LeftButton)

    pending = sessions.active_test_session()
    assert pending is not None
    assert pending.state.value == "pending"
    assert asset.exists()
    assert overlay.title.text() == "5 秒后继续"
    controller.stop()
