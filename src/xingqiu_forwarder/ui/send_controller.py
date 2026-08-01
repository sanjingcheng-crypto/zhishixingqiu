from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Signal, QObject

from ..app_context import AppContext
from ..sender import SendResult
from ..send_session import SendSessionStore
from ..models import SendOutcome
from ..test_card import create_test_card
from ..wechat import UserInterrupted, WechatSendUncertain
from .overlay import SendOverlay


class SendThread(QThread):
    completed = Signal(object)

    def __init__(self, context: AppContext, token: int, post_id: int) -> None:
        super().__init__()
        self.context = context
        self.token = token
        self.post_id = post_id

    def run(self) -> None:
        result = self.context.sender.send_next(
            lambda: self.context.input_monitor.changed_since(self.token),
            post_id=self.post_id,
        )
        self.completed.emit(result)


class TestSendThread(QThread):
    completed = Signal(object)

    def __init__(self, context: AppContext, token: int, image_path: Path) -> None:
        super().__init__()
        self.context = context
        self.token = token
        self.image_path = image_path

    def run(self) -> None:
        try:
            self.context.wechat.send_image(
                "文件传输助手",
                self.image_path,
                input_changed=lambda: self.context.input_monitor.changed_since(self.token),
                require_group=False,
            )
        except UserInterrupted as error:
            self.completed.emit(SendResult("uncertain" if error.uncertain else "paused", detail=str(error)))
        except WechatSendUncertain as error:
            self.completed.emit(SendResult("uncertain", detail=str(error)))
        except Exception as error:
            self.completed.emit(SendResult("failed", detail=str(error)))
        else:
            self.completed.emit(SendResult("sent"))


class SendController(QObject):
    status_changed = Signal(str)
    real_send_confirmation_required = Signal(list)
    records_changed = Signal()
    focus_requested = Signal()

    def __init__(self, context: AppContext, overlay: SendOverlay) -> None:
        super().__init__()
        self.context = context
        self.overlay = overlay
        sender = getattr(context, "sender", None)
        self.sessions = (
            getattr(context, "sessions", None)
            or getattr(sender, "sessions", None)
            or SendSessionStore(context.storage)
        )
        self.thread: SendThread | TestSendThread | None = None
        self.current_post_id: int | None = None
        self.input_token = 0
        self.postponed = False
        self.awaiting_real_send_confirmation = False
        self.pending_test_path: Path | None = None
        self.test_session_id: int | None = None
        self.current_uncertain_delivery_id: int | None = None
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(1000)
        self.poll_timer.timeout.connect(self._poll)
        self.collapse_timer = QTimer(self)
        self.collapse_timer.setSingleShot(True)
        self.collapse_timer.timeout.connect(self.overlay.hide)
        self.postpone_timer = QTimer(self)
        self.postpone_timer.setSingleShot(True)
        self.postpone_timer.timeout.connect(self._postpone_finished)
        self.overlay.countdown_finished.connect(self._start_send)
        self.overlay.continue_requested.connect(self._continue)
        self.overlay.retry_requested.connect(self._retry_uncertain)
        self.overlay.postpone_requested.connect(self._postpone)

    def start(self) -> None:
        self.context.input_monitor.start()
        self._restore_persistent_session()
        self.poll_timer.start()

    def stop(self) -> None:
        self.poll_timer.stop()
        self.collapse_timer.stop()
        self.postpone_timer.stop()
        thread = self.thread
        if thread is not None and thread.isRunning():
            thread.requestInterruption()
            if not thread.wait(10_000):
                thread.terminate()
                thread.wait(2_000)
        self.thread = None
        self.context.input_monitor.stop()

    def request_test_send(self) -> None:
        if self.thread is not None or self.overlay.isVisible() or self.pending_test_path is not None:
            raise RuntimeError("当前已有发送任务，请稍后再试")
        test_path = create_test_card(
            self.context.paths.temporary / "wechat-test-card.png",
            str(self.context.storage.get_setting("planet_name", "尚未配置")),
        )
        try:
            session = self.sessions.create_test_session(test_path)
        except Exception:
            test_path.unlink(missing_ok=True)
            raise
        self.test_session_id = session.id
        self.pending_test_path = session.asset_path
        self.current_post_id = None
        self.input_token = self.context.input_monitor.token()
        self.overlay.show_preparing(5)
        self.status_changed.emit("等待发送测试图到文件传输助手")

    def is_busy(self) -> bool:
        return bool(
            self.thread is not None
            or self.overlay.isVisible()
            or self.pending_test_path is not None
            or self.current_post_id is not None
            or self.postponed
            or self.sessions.has_unresolved_send
            or self.sessions.has_active_test_send
        )

    def request_manual_send(self, post_id: int, target_names: list[str]) -> None:
        if self.is_busy():
            raise RuntimeError("当前已有发送任务，请稍后再试")
        states = self.sessions.real_delivery_states(post_id)
        queued_names = list(dict.fromkeys(item.target_name for item in states))
        if not states or self.sessions.next_real_delivery(post_id) is None:
            raise RuntimeError("手动发送任务没有可发送内容")
        if queued_names != target_names:
            raise RuntimeError("目标群在确认后发生变化，请重新操作")
        payload = self.context.storage.get_post_payload(post_id)
        current_names = [
            route.target_name
            for route in self.context.storage.enabled_routes_for_planet(payload.planet_id)
        ]
        if current_names != target_names:
            raise RuntimeError("目标群在确认后发生变化，请重新操作")
        self.context.storage.set_setting(
            "real_send_confirmation_signature",
            self._target_signature(self._current_confirmation_labels()),
        )
        confirm_routes = getattr(self.context.storage, "confirm_enabled_routes", None)
        if callable(confirm_routes):
            confirm_routes()
        self.current_post_id = post_id
        self.input_token = self.context.input_monitor.token()
        self.overlay.show_preparing(5)
        self.status_changed.emit("等待发送文章到目标")

    def resume_post_from_record(self, post_id: int) -> None:
        if self.thread is not None or self.pending_test_path is not None:
            raise RuntimeError("当前已有发送任务，请等待任务结束")
        if self.current_post_id not in (None, post_id):
            raise RuntimeError("另一个发送任务正在等待处理")
        if not self.context.storage.post_page_paths(post_id):
            raise RuntimeError("这条记录没有可恢复的发送内容，请重新获取文章后发送")
        self.sessions.resume_real_post(post_id)
        if self.sessions.next_real_delivery(post_id) is None:
            raise RuntimeError("这条记录没有可继续发送的内容")
        self._prepare_record_recovery(post_id, "准备从上次安全检查点继续")

    def resolve_uncertain_from_record(
        self,
        post_id: int,
        delivery_id: int,
        *,
        was_sent: bool,
    ) -> None:
        if self.thread is not None or self.pending_test_path is not None:
            raise RuntimeError("当前已有发送任务，请等待任务结束")
        if self.current_post_id not in (None, post_id):
            raise RuntimeError("另一个发送任务正在等待处理")
        self.sessions.resolve_real_delivery(delivery_id, was_sent=was_sent)
        if self.current_uncertain_delivery_id == delivery_id:
            self.current_uncertain_delivery_id = None
        self.records_changed.emit()
        if self.sessions.next_real_delivery(post_id) is not None:
            detail = "已标记为未发送，准备重新发送" if not was_sent else "已确认发送成功，准备继续"
            self._prepare_record_recovery(post_id, detail)
            return
        self.current_post_id = None
        self.overlay.show_success()
        self.status_changed.emit("待确认记录已处理")

    def _prepare_record_recovery(self, post_id: int, status: str) -> None:
        self.collapse_timer.stop()
        self.postpone_timer.stop()
        self.postponed = False
        self.current_post_id = post_id
        self.input_token = self.context.input_monitor.token()
        self.overlay.show_preparing(5, continuing=True)
        self.status_changed.emit(status)
        self.records_changed.emit()

    def _poll(self) -> None:
        if self.thread is not None or self.postponed or self.overlay.isVisible():
            return
        if self.sessions.has_unresolved_send:
            self._restore_persistent_session()
            return
        if not self.context.storage.get_setting("monitor_enabled", False):
            return
        delivery = self.sessions.next_real_delivery()
        if delivery is None:
            return
        target_names = self._current_confirmation_labels()
        if self.context.storage.get_setting("real_send_confirmation_signature", "") != self._target_signature(target_names):
            if not self.awaiting_real_send_confirmation:
                self.awaiting_real_send_confirmation = True
                self.status_changed.emit("等待首次真实发送确认")
                self.real_send_confirmation_required.emit(target_names)
            return
        self.current_post_id = delivery.post_id
        self.input_token = self.context.input_monitor.token()
        self.overlay.show_preparing(5)
        self.status_changed.emit("等待用户停止键鼠操作")

    def _start_send(self) -> None:
        if self.context.input_monitor.changed_since(self.input_token):
            if self.current_post_id is not None:
                self.sessions.pause_real_before_send(self.current_post_id)
            self.overlay.show_paused()
            self.collapse_timer.start(30_000)
            self.status_changed.emit("已因用户操作暂停")
            self.current_post_id = None
            return
        if self.pending_test_path is not None:
            if self.test_session_id is None:
                raise RuntimeError("测试发送会话缺少持久化记录")
            self.sessions.begin_test_session(self.test_session_id)
            self.overlay.show_sending(1, 1, 1, 1)
            self.thread = TestSendThread(self.context, self.input_token, self.pending_test_path)
            self.thread.completed.connect(self._test_send_completed)
            self.thread.finished.connect(self.thread.deleteLater)
            self.thread.start()
            return
        delivery = self.sessions.next_real_delivery(self.current_post_id)
        if delivery is None:
            self.overlay.hide()
            return
        states = self.sessions.real_delivery_states(delivery.post_id)
        group_orders = sorted({item.target_order for item in states})
        pages = [item for item in states if item.target_order == delivery.target_order]
        asset = self.context.storage.page_asset(delivery.post_id, delivery.page_index)
        self.overlay.show_sending(
            group_index=group_orders.index(delivery.target_order) + 1,
            group_count=len(group_orders),
            page_index=delivery.page_index + 1,
            page_count=len(pages),
            item_label="PDF" if asset.media_type == "pdf" else "图片",
            target_type=delivery.target_type.value,
            target_name=delivery.target_name,
        )
        self.thread = SendThread(self.context, self.input_token, delivery.post_id)
        self.thread.completed.connect(self._send_completed)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.start()

    def _send_completed(self, result: SendResult) -> None:
        self.thread = None
        self.records_changed.emit()
        if result.status == "sent":
            next_delivery = self.sessions.next_real_delivery(self.current_post_id)
            if next_delivery is not None and next_delivery.post_id == self.current_post_id:
                target_changed = bool(
                    result.delivery is not None
                    and next_delivery.target_order != result.delivery.target_order
                )
                wait_ms = 5_000 if target_changed else 2_000
                self.status_changed.emit(
                    "等待 5 秒后切换下一个目标"
                    if target_changed
                    else "等待 2 秒后发送下一项"
                )
                QTimer.singleShot(wait_ms, self._start_send)
                return
            self.overlay.show_success()
            self.focus_requested.emit()
            self.status_changed.emit("发送完成")
            self.current_post_id = None
            return
        if result.status == "paused":
            self.focus_requested.emit()
            self.overlay.show_paused()
            self.collapse_timer.start(30_000)
            self.status_changed.emit("已因用户操作暂停")
            self.current_post_id = None
            return
        if result.status == "uncertain":
            self.focus_requested.emit()
            self.current_uncertain_delivery_id = None if result.delivery is None else result.delivery.id
            self.overlay.show_uncertain(result.detail or "请检查微信中的发送结果")
            self.status_changed.emit("发送结果待确认")
            self.current_post_id = None
            return
        self.focus_requested.emit()
        self.overlay.show_error(result.detail or "微信发送失败")
        self.status_changed.emit("微信发送失败")
        self.current_post_id = None

    def _continue(self) -> None:
        self.collapse_timer.stop()
        test_session = self.sessions.active_test_session()
        if test_session is not None and test_session.state.value == "uncertain":
            self.sessions.resolve_test_session(test_session.id, was_sent=True)
            self.context.storage.set_setting("test_send_completed_at", self._now())
            self.records_changed.emit()
            self._clear_test_card()
            self.overlay.show_success()
            self.status_changed.emit("已确认测试图在微信中重试成功")
            return
        if self.current_uncertain_delivery_id is not None:
            delivery_id = self.current_uncertain_delivery_id
            self.current_uncertain_delivery_id = None
            self.sessions.resolve_real_delivery(delivery_id, was_sent=True)
            self.records_changed.emit()
            if (
                self.current_post_id is not None
                and self.sessions.next_real_delivery(self.current_post_id) is not None
            ):
                self.input_token = self.context.input_monitor.token()
                self.overlay.show_preparing(5, continuing=True)
                self.status_changed.emit("已确认重试成功，准备继续发送")
                return
            self.overlay.show_success()
            self.status_changed.emit("已确认微信重试成功")
            self.current_post_id = None
            return
        if self.pending_test_path is not None:
            self.input_token = self.context.input_monitor.token()
            self.overlay.show_preparing(5, continuing=True)
            return
        if self.current_post_id is None:
            return
        try:
            self.sessions.resume_real_post(self.current_post_id)
        except ValueError as error:
            self.overlay.show_error(str(error))
            return
        self.input_token = self.context.input_monitor.token()
        self.overlay.show_preparing(5, continuing=True)

    def _postpone(self) -> None:
        self.collapse_timer.stop()
        self.overlay.hide()
        test_session = self.sessions.active_test_session()
        if test_session is not None and test_session.state.value == "uncertain":
            self.postponed = True
            self.postpone_timer.start(10 * 60 * 1000)
            self.status_changed.emit("测试发送结果未确认，可重新发送测试图")
            return
        if self.sessions.has_unresolved_send:
            self.postponed = True
            self.postpone_timer.start(10 * 60 * 1000)
            self.status_changed.emit("发送结果仍待确认，已稍后提醒")
            return
        if self.pending_test_path is not None:
            if self.test_session_id is not None:
                self.sessions.cancel_test_session(self.test_session_id)
            self._clear_test_card()
            self.status_changed.emit("已取消测试发送")
            return
        if self.current_post_id is None:
            self.status_changed.emit("提示已关闭")
            return
        self.postponed = True
        self.postpone_timer.start(10 * 60 * 1000)
        self.status_changed.emit("已推迟10分钟")

    def _retry_uncertain(self) -> None:
        self.collapse_timer.stop()
        test_session = self.sessions.active_test_session()
        if test_session is not None and test_session.state.value == "uncertain":
            self.sessions.resolve_test_session(test_session.id, was_sent=False)
            self.input_token = self.context.input_monitor.token()
            self.overlay.show_preparing(5, continuing=True)
            self.status_changed.emit("已确认测试图未发送，准备重试")
            return
        delivery = self.sessions.unresolved_real_delivery()
        if delivery is None:
            return
        self.sessions.resolve_real_delivery(delivery.id, was_sent=False)
        self.current_uncertain_delivery_id = None
        self._prepare_record_recovery(delivery.post_id, "已确认未发送，准备重试")

    def _postpone_finished(self) -> None:
        self.postponed = False
        if (
            self.current_post_id is not None
            and self.sessions.next_real_delivery(self.current_post_id) is not None
        ):
            self.input_token = self.context.input_monitor.token()
            self.overlay.show_preparing(5, continuing=True)
            self.status_changed.emit("准备继续发送")
            return
        self.status_changed.emit("有待处理发送任务")

    def confirm_real_send(self, target_names: list[str]) -> None:
        current_names = self._current_confirmation_labels()
        if target_names != current_names:
            self.awaiting_real_send_confirmation = False
            self.status_changed.emit("目标群已变化，需要重新确认")
            return
        self.context.storage.set_setting(
            "real_send_confirmation_signature",
            self._target_signature(current_names),
        )
        confirm_routes = getattr(self.context.storage, "confirm_enabled_routes", None)
        if callable(confirm_routes):
            confirm_routes()
        self.awaiting_real_send_confirmation = False
        self.status_changed.emit("真实发送已确认")

    def decline_real_send(self) -> None:
        self.awaiting_real_send_confirmation = False
        self.context.storage.set_setting("monitor_enabled", False)
        self.status_changed.emit("已取消真实发送并暂停监控")

    def _test_send_completed(self, result: SendResult) -> None:
        self.thread = None
        self.focus_requested.emit()
        session_id = self.test_session_id
        if session_id is None:
            self.overlay.show_error("测试发送会话缺少持久化记录")
            self.status_changed.emit("测试发送会话缺少持久化记录")
            return
        if result.status == "sent":
            self.sessions.finish_test_session(session_id, SendOutcome.SENT)
            self.context.storage.set_setting("test_send_completed_at", self._now())
            self.records_changed.emit()
            self._clear_test_card()
            self.overlay.show_success()
            self.status_changed.emit("测试图已发送到文件传输助手")
            return
        if result.status == "paused":
            self.sessions.finish_test_session(session_id, SendOutcome.PAUSED, result.detail)
            self.overlay.show_paused()
            self.collapse_timer.start(30_000)
            self.status_changed.emit("测试发送已因用户操作暂停")
            return
        detail = "测试发送结果待确认" if result.status == "uncertain" else (result.detail or "测试发送失败")
        if result.status == "uncertain":
            self.sessions.finish_test_session(
                session_id, SendOutcome.UNCERTAIN, result.detail or detail
            )
            self.overlay.show_uncertain(result.detail or detail)
        else:
            self.sessions.finish_test_session(session_id, SendOutcome.FAILED, detail)
            self._clear_test_card()
            self.overlay.show_error(detail)
        self.status_changed.emit(detail)

    def _clear_test_card(self) -> None:
        path = self.pending_test_path
        self.pending_test_path = None
        self.test_session_id = None
        if path is not None:
            path.unlink(missing_ok=True)

    def _restore_persistent_session(self) -> None:
        test_session = self.sessions.active_test_session()
        if test_session is not None:
            self.test_session_id = test_session.id
            self.pending_test_path = test_session.asset_path
            if test_session.state.value == "uncertain":
                self.overlay.show_uncertain(test_session.detail or "测试发送结果待确认")
            elif test_session.state.value == "paused":
                self.overlay.show_paused("测试发送已暂停")
            else:
                self.overlay.show_paused("测试发送尚未开始")
            return
        delivery = self.sessions.unresolved_real_delivery()
        if delivery is not None:
            self.current_uncertain_delivery_id = delivery.id
            self.current_post_id = delivery.post_id
            self.overlay.show_uncertain(delivery.error or "请检查微信中的发送结果")

    @staticmethod
    def _now() -> str:
        from ..models import utc_now_iso

        return utc_now_iso()

    @staticmethod
    def _target_signature(target_names: list[str]) -> str:
        return hashlib.sha256("\n".join(target_names).encode("utf-8")).hexdigest()

    def _current_confirmation_labels(self) -> list[str]:
        labels = []
        for route in self.context.storage.list_forward_routes():
            if not route.enabled:
                continue
            kind = "群聊" if route.target_type.value == "group" else "个人"
            labels.append(f"{route.owner_name} → {kind} {route.target_name}")
        if labels:
            return labels
        return [target.name for target in self.context.storage.list_target_groups()]
