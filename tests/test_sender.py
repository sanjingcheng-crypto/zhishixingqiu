from __future__ import annotations

from pathlib import Path

from xingqiu_forwarder.models import DeliveryState, PostPayload, PostState
from xingqiu_forwarder.security import EncryptedFileVault, PlaintextProtector
from xingqiu_forwarder.sender import SendCoordinator
from xingqiu_forwarder.storage import Storage
from xingqiu_forwarder.wechat import UserInterrupted, WechatSendUncertain


class FakeWechat:
    def __init__(self, result: str = "sent") -> None:
        self.result = result
        self.calls: list[tuple[str, bytes]] = []
        self.file_calls: list[tuple[str, str, bytes]] = []

    def send_image(self, target, image_path, input_changed, require_group=True) -> None:
        self.calls.append((target, image_path.read_bytes()))
        if self.result == "paused":
            raise UserInterrupted(uncertain=False)
        if self.result == "uncertain":
            raise UserInterrupted(uncertain=True)
        if self.result == "send_interrupted":
            raise WechatSendUncertain("微信显示红色叹号")
        if self.result == "failed":
            raise RuntimeError("微信控件异常")

    def send_file(self, target, file_path, input_changed, require_group=True) -> None:
        self.file_calls.append((target, file_path.name, file_path.read_bytes()))


def configured(tmp_path: Path, wechat: FakeWechat):
    protector = PlaintextProtector()
    storage = Storage(tmp_path / "state.db", protector)
    storage.add_target_group("群一")
    vault = EncryptedFileVault(tmp_path / "records", tmp_path / "temp", protector)
    encrypted = vault.store("topic/page-01.png.dpapi", b"image-bytes")
    post_id = storage.enqueue_post(
        PostPayload(
            topic_id="topic",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="正文",
        ),
        [(str(encrypted), 1080, 1200)],
    )
    return storage, vault, post_id, SendCoordinator(storage, vault, wechat)


def test_sender_materializes_encrypted_page_and_marks_sent(tmp_path: Path) -> None:
    wechat = FakeWechat()
    storage, _vault, post_id, sender = configured(tmp_path, wechat)

    result = sender.send_next(lambda: False)

    assert result.status == "sent"
    assert wechat.calls == [("群一", b"image-bytes")]
    assert storage.get_post_state(post_id) is PostState.COMPLETE
    assert not list((tmp_path / "temp").glob("*.png"))


def test_sender_pauses_safely_before_click(tmp_path: Path) -> None:
    wechat = FakeWechat("paused")
    storage, _vault, post_id, sender = configured(tmp_path, wechat)

    result = sender.send_next(lambda: False)

    assert result.status == "paused"
    assert storage.get_post_state(post_id) is PostState.PAUSED
    assert storage.delivery_states(post_id)[0].state is DeliveryState.PENDING


def test_sender_requires_confirmation_when_click_result_is_uncertain(tmp_path: Path) -> None:
    wechat = FakeWechat("uncertain")
    storage, _vault, post_id, sender = configured(tmp_path, wechat)

    result = sender.send_next(lambda: False)

    assert result.status == "uncertain"
    assert storage.get_post_state(post_id) is PostState.NEEDS_ATTENTION
    assert storage.delivery_states(post_id)[0].state is DeliveryState.UNCERTAIN


def test_sender_marks_wechat_red_exclamation_as_uncertain_without_retry(tmp_path: Path) -> None:
    wechat = FakeWechat("send_interrupted")
    storage, _vault, post_id, sender = configured(tmp_path, wechat)

    result = sender.send_next(lambda: False)

    assert result.status == "uncertain"
    assert len(wechat.calls) == 1
    assert storage.get_post_state(post_id) is PostState.NEEDS_ATTENTION
    assert storage.delivery_states(post_id)[0].state is DeliveryState.UNCERTAIN


def test_sender_does_not_automatically_retry_wechat_failure(tmp_path: Path) -> None:
    wechat = FakeWechat("failed")
    storage, _vault, post_id, sender = configured(tmp_path, wechat)

    result = sender.send_next(lambda: False)

    assert result.status == "failed"
    assert storage.get_post_state(post_id) is PostState.NEEDS_ATTENTION
    assert storage.next_pending_delivery() is None


def test_sender_blocks_other_posts_while_a_send_is_uncertain(tmp_path: Path) -> None:
    wechat = FakeWechat()
    storage, vault, first_post_id, sender = configured(tmp_path, wechat)
    first = storage.next_pending_delivery(first_post_id)
    assert first is not None
    storage.begin_delivery(first.id)
    storage.mark_delivery_failed(first.id, "发送结果待确认", uncertain=True)
    second_asset = vault.store("topic-two/page-01.png.dpapi", b"second-image")
    second_post_id = storage.enqueue_manual_post(
        PostPayload(
            topic_id="topic-two",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T13:00:00+08:00",
            text="第二篇正文",
        ),
        "topic-two#manual#test",
        [(str(second_asset), 1080, 1200)],
    )

    result = sender.send_next(lambda: False, post_id=second_post_id)

    assert result.status == "blocked"
    assert "待确认" in result.detail
    assert wechat.calls == []


def test_sender_can_target_manual_post_while_an_older_post_is_pending(tmp_path: Path) -> None:
    wechat = FakeWechat()
    storage, vault, older_post_id, sender = configured(tmp_path, wechat)
    manual_encrypted = vault.store("manual/page-01.png.dpapi", b"manual-image")
    manual_post_id = storage.enqueue_manual_post(
        PostPayload(
            topic_id="latest-topic",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T13:00:00+08:00",
            text="最新正文",
        ),
        "latest-topic#manual#test",
        [(str(manual_encrypted), 1080, 1200)],
    )

    result = sender.send_next(lambda: False, post_id=manual_post_id)

    assert result.status == "sent"
    assert wechat.calls == [("群一", b"manual-image")]
    assert storage.get_post_state(manual_post_id) is PostState.COMPLETE
    assert storage.next_pending_delivery(older_post_id) is not None


def test_sender_sends_pdf_as_file_with_original_name(tmp_path: Path) -> None:
    wechat = FakeWechat()
    protector = PlaintextProtector()
    storage = Storage(tmp_path / "state.db", protector)
    storage.add_target_group("群一")
    vault = EncryptedFileVault(tmp_path / "records", tmp_path / "temp", protector)
    encrypted = vault.store("pdf-topic/attachment-01.pdf.dpapi", b"%PDF-test")
    post_id = storage.enqueue_post(
        PostPayload(
            topic_id="pdf-topic",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="PDF 文章",
        ),
        [],
        encrypted_files=[(str(encrypted), "行业报告.pdf", 9)],
    )
    sender = SendCoordinator(storage, vault, wechat)

    result = sender.send_next(lambda: False)

    assert result.status == "sent"
    assert wechat.calls == []
    assert wechat.file_calls == [("群一", "行业报告.pdf", b"%PDF-test")]
    assert storage.get_post_state(post_id) is PostState.COMPLETE
    assert not list((tmp_path / "temp").iterdir())


def test_multiple_pdfs_are_sent_in_original_order_to_each_group(tmp_path: Path) -> None:
    wechat = FakeWechat()
    protector = PlaintextProtector()
    storage = Storage(tmp_path / "state.db", protector)
    storage.add_target_group("群一")
    storage.add_target_group("群二")
    vault = EncryptedFileVault(tmp_path / "records", tmp_path / "temp", protector)
    first = vault.store("pdf-topic/attachment-01.pdf.dpapi", b"%PDF-one")
    second = vault.store("pdf-topic/attachment-02.pdf.dpapi", b"%PDF-two")
    post_id = storage.enqueue_post(
        PostPayload(
            topic_id="pdf-topic",
            planet_id="planet",
            planet_name="星球",
            owner_id="owner",
            owner_name="星主",
            published_at="2026-07-29T12:00:00+08:00",
            text="PDF 文章",
        ),
        [],
        encrypted_files=[
            (str(first), "一.pdf", 8),
            (str(second), "二.pdf", 8),
        ],
    )
    sender = SendCoordinator(storage, vault, wechat)

    while storage.next_pending_delivery(post_id) is not None:
        assert sender.send_next(lambda: False, post_id=post_id).status == "sent"

    assert [(target, name) for target, name, _body in wechat.file_calls] == [
        ("群一", "一.pdf"),
        ("群一", "二.pdf"),
        ("群二", "一.pdf"),
        ("群二", "二.pdf"),
    ]
