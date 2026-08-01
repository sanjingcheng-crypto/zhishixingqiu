from __future__ import annotations

from pathlib import Path

from .models import Delivery, SendOutcome, SendSessionState, TestSendSession
from .send_state import transition_send_session
from .storage import Storage


class SendSessionStore:
    """Persistent send-session interface for real deliveries."""

    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    def recover_after_restart(self) -> int:
        real = self.storage.recover_interrupted_deliveries()
        test = self.storage.recover_interrupted_test_send_sessions()
        return real + test

    @property
    def has_unresolved_send(self) -> bool:
        return self.storage.has_uncertain_delivery()

    @property
    def has_active_test_send(self) -> bool:
        return self.active_test_session() is not None

    def next_real_delivery(self, post_id: int | None = None) -> Delivery | None:
        if self.has_unresolved_send or self.has_active_test_send:
            return None
        return self.storage.next_pending_delivery(post_id)

    def unresolved_real_delivery(self) -> Delivery | None:
        return self.storage.unresolved_real_delivery()

    def real_delivery_states(self, post_id: int) -> list[Delivery]:
        return self.storage.delivery_states(post_id)

    def resume_real_post(self, post_id: int) -> None:
        self.storage.resume_post(post_id)

    def pause_real_before_send(self, post_id: int) -> None:
        self.storage.pause_before_send(post_id)

    def begin_real_delivery(self, delivery_id: int) -> Delivery:
        if self.has_unresolved_send:
            raise ValueError("存在发送结果待确认项目，不能开始新的真实发送")
        if self.has_active_test_send:
            raise ValueError("测试发送会话尚未结束，不能开始新的真实发送")
        return self.storage.begin_delivery(delivery_id)

    def finish_real_delivery(
        self,
        delivery_id: int,
        outcome: SendOutcome,
        detail: str = "",
    ) -> None:
        target = transition_send_session(SendSessionState.SENDING, outcome)
        if target is SendSessionState.COMPLETE:
            self.storage.mark_delivery_sent(delivery_id)
            return
        if target is SendSessionState.PAUSED:
            self.storage.pause_delivery_for_user_input(delivery_id, uncertain=False)
            return
        if target is SendSessionState.UNCERTAIN:
            self.storage.mark_delivery_failed(delivery_id, detail or "发送结果待确认", uncertain=True)
            return
        if target is SendSessionState.FAILED:
            self.storage.mark_delivery_failed(delivery_id, detail or "发送失败", uncertain=False)
            return
        raise ValueError(f"真实发送不支持结果：{outcome.value}")

    def resolve_real_delivery(self, delivery_id: int, *, was_sent: bool) -> None:
        self.storage.resolve_uncertain(delivery_id, was_sent=was_sent)

    def create_test_session(self, asset_path: Path) -> TestSendSession:
        if self.has_unresolved_send:
            raise ValueError("存在发送结果待确认项目，不能开始测试发送")
        return self.storage.create_test_send_session(asset_path)

    def active_test_session(self) -> TestSendSession | None:
        return self.storage.active_test_send_session()

    def begin_test_session(self, session_id: int) -> TestSendSession:
        if self.has_unresolved_send:
            raise ValueError("存在发送结果待确认项目，不能开始测试发送")
        return self.storage.begin_test_send_session(session_id)

    def finish_test_session(
        self, session_id: int, outcome: SendOutcome, detail: str = ""
    ) -> None:
        self.storage.finish_test_send_session(session_id, outcome, detail)

    def cancel_test_session(self, session_id: int) -> None:
        self.storage.cancel_test_send_session(session_id)

    def resolve_test_session(self, session_id: int, *, was_sent: bool) -> None:
        self.storage.resolve_test_send_session(session_id, was_sent=was_sent)
