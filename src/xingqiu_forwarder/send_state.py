from __future__ import annotations

from .models import SendOutcome, SendSessionState


_SENDING_TRANSITIONS = {
    SendOutcome.SENT: SendSessionState.COMPLETE,
    SendOutcome.PAUSED: SendSessionState.PAUSED,
    SendOutcome.UNCERTAIN: SendSessionState.UNCERTAIN,
    SendOutcome.FAILED: SendSessionState.FAILED,
    SendOutcome.CANCELLED: SendSessionState.CANCELLED,
}


def transition_send_session(
    current: SendSessionState,
    outcome: SendOutcome,
) -> SendSessionState:
    if current is not SendSessionState.SENDING:
        raise ValueError("只有发送中的会话可以记录发送结果")
    return _SENDING_TRANSITIONS[outcome]
