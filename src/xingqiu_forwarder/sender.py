from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

from .models import Delivery, SendOutcome
from .security import EncryptedFileVault
from .send_session import SendSessionStore
from .storage import Storage
from .wechat import UserInterrupted, WechatSendUncertain


class WechatGateway(Protocol):
    def send_image(self, target, image_path, input_changed, require_group=True) -> None: ...
    def send_file(self, target, file_path, input_changed, require_group=True) -> None: ...


@dataclass(frozen=True)
class SendResult:
    status: str
    delivery: Delivery | None = None
    detail: str = ""


class SendCoordinator:
    def __init__(
        self,
        storage: Storage,
        vault: EncryptedFileVault,
        wechat: WechatGateway,
        sessions: SendSessionStore | None = None,
    ) -> None:
        self.storage = storage
        self.vault = vault
        self.wechat = wechat
        self.sessions = sessions or SendSessionStore(storage)
        if sessions is None:
            self.sessions.recover_after_restart()

    def send_next(
        self,
        input_changed: Callable[[], bool],
        post_id: int | None = None,
    ) -> SendResult:
        if self.sessions.has_unresolved_send:
            return SendResult("blocked", detail="存在发送结果待确认项目，真实发送已暂停")
        if self.sessions.has_active_test_send:
            return SendResult("blocked", detail="测试发送会话尚未结束，真实发送已暂停")
        delivery = self.sessions.next_real_delivery(post_id)
        if delivery is None:
            return SendResult("empty")
        self.sessions.begin_real_delivery(delivery.id)
        asset = self.storage.page_asset(delivery.post_id, delivery.page_index)
        try:
            require_group = delivery.target_type.value == "group"
            suffix = ".pdf" if asset.media_type == "pdf" else ".png"
            with self.vault.materialize(
                asset.encrypted_path,
                suffix=suffix,
                display_name=asset.display_name if asset.media_type == "pdf" else None,
            ) as materialized_path:
                if asset.media_type == "pdf":
                    self.wechat.send_file(
                        delivery.target_name,
                        materialized_path,
                        input_changed=input_changed,
                        require_group=require_group,
                    )
                else:
                    self.wechat.send_image(
                        delivery.target_name,
                        materialized_path,
                        input_changed=input_changed,
                        require_group=require_group,
                    )
        except UserInterrupted as error:
            self.sessions.finish_real_delivery(
                delivery.id,
                SendOutcome.UNCERTAIN if error.uncertain else SendOutcome.PAUSED,
                str(error),
            )
            return SendResult(
                "uncertain" if error.uncertain else "paused",
                delivery,
                str(error),
            )
        except WechatSendUncertain as error:
            self.sessions.finish_real_delivery(delivery.id, SendOutcome.UNCERTAIN, str(error))
            return SendResult("uncertain", delivery, str(error))
        except Exception as error:
            self.sessions.finish_real_delivery(delivery.id, SendOutcome.FAILED, str(error))
            return SendResult("failed", delivery, str(error))
        retry_count = int(getattr(self.wechat, "last_retry_count", 0) or 0)
        if retry_count:
            self.storage.record_delivery_retry_count(delivery.id, retry_count)
        self.sessions.finish_real_delivery(delivery.id, SendOutcome.SENT)
        return SendResult("sent", delivery)
