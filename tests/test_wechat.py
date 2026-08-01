from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from pywinauto.timings import TimeoutError as PywinautoTimeoutError

from xingqiu_forwarder.wechat import (
    PyWeixinAdapter,
    WechatEnvironment,
    WechatError,
    WechatNotVisible,
    WechatSendUncertain,
)


class _Locator:
    Weixin = {"title": "微信"}
    Search = {"title": "搜索"}
    SearchResult = {"auto_id": "search_list"}
    CurrentChatNameText = {"auto_id": "chat_name"}


class _Rectangle:
    def __init__(self, left: int, top: int) -> None:
        self.left = left
        self.top = top


class _ElementInfo:
    def __init__(self, name: str = "") -> None:
        self.name = name


class _Message:
    def __init__(self, text: str = "", child_names: tuple[str, ...] = ()) -> None:
        self._text = text
        self.element_info = _ElementInfo(text)
        self._children = [Mock(window_text=Mock(return_value=name), element_info=_ElementInfo(name)) for name in child_names]
        self.click_input = Mock()

    def window_text(self) -> str:
        return self._text

    def descendants(self):
        return self._children


def _adapter(monkeypatch, main_window: Mock, tools: Mock) -> PyWeixinAdapter:
    adapter = PyWeixinAdapter(runtime_root=Mock())
    monkeypatch.setattr(
        adapter,
        "environment",
        lambda: WechatEnvironment(True, True, language="简体中文"),
    )
    navigator = Mock()
    navigator.open_weixin.return_value = main_window
    monkeypatch.setattr(
        adapter,
        "_imports",
        lambda: (
            navigator,
            Mock(),
            tools,
            Mock(),
            Mock(),
            _Locator,
            _Locator,
            _Locator,
            _Locator,
        ),
    )
    return adapter


def test_validate_target_activates_search_before_typing(monkeypatch) -> None:
    main_window = Mock()
    search_edit = Mock()
    main_window.descendants.return_value = [search_edit]
    result_list = Mock()
    header = Mock()
    header.window_text.return_value = "最常使用"
    match = Mock()
    match.window_text.return_value = "我爱我家"
    match.class_name.return_value = "mmui::SearchContentCellView"
    result_list.children.return_value = [header, match]
    main_window.child_window.return_value.wait.return_value = result_list
    main_window.child_window.return_value.window_text.side_effect = [
        "【雨果跨境】深圳DTC出海交流群",
        "我爱我家",
    ]
    tools = Mock()
    tools.is_group_chat.return_value = True
    adapter = _adapter(monkeypatch, main_window, tools)
    legacy = Mock()
    get_interface = Mock(return_value=legacy)
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.uia_defs.get_elem_interface",
        get_interface,
    )

    adapter.validate_target("我爱我家")

    assert search_edit.method_calls[-2:] == [call.click_input(), call.set_text("我爱我家")]
    main_window.set_focus.assert_called_once_with()
    get_interface.assert_called_once_with(
        match.element_info.element,
        "LegacyIAccessible",
    )
    legacy.DoDefaultAction.assert_called_once_with()
    assert main_window.child_window.return_value.window_text.call_count == 2


def test_validate_target_reports_missing_search_box(monkeypatch) -> None:
    main_window = Mock()
    main_window.descendants.return_value = []
    adapter = _adapter(monkeypatch, main_window, Mock())

    with pytest.raises(WechatNotVisible, match="搜索框不可见"):
        adapter.validate_target("我爱我家")


def test_selects_left_conversation_search_instead_of_global_search() -> None:
    conversation_search = Mock()
    conversation_search.is_visible.return_value = True
    conversation_search.is_enabled.return_value = True
    conversation_search.rectangle.return_value = _Rectangle(260, 40)
    global_search = Mock()
    global_search.is_visible.return_value = True
    global_search.is_enabled.return_value = True
    global_search.rectangle.return_value = _Rectangle(760, 40)

    selected = PyWeixinAdapter._select_conversation_search(
        [global_search, conversation_search]
    )

    assert selected is conversation_search


def test_accepts_target_that_finishes_switching_at_timeout(monkeypatch) -> None:
    main_window = Mock()
    search_edit = Mock()
    main_window.descendants.return_value = [search_edit]
    result_list = Mock()
    match = Mock()
    match.window_text.return_value = "小鱼群"
    match.class_name.return_value = "mmui::SearchContentCellView"
    result_list.children.return_value = [match]
    main_window.child_window.return_value.wait.return_value = result_list
    main_window.child_window.return_value.window_text.return_value = "小鱼群"
    tools = Mock()
    tools.is_group_chat.return_value = True
    adapter = _adapter(monkeypatch, main_window, tools)
    legacy = Mock()
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.uia_defs.get_elem_interface",
        Mock(return_value=legacy),
    )
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.wait_until",
        Mock(side_effect=PywinautoTimeoutError("timed out")),
    )

    adapter.validate_target("小鱼群")

    legacy.DoDefaultAction.assert_called_once_with()


def test_validation_recovers_when_default_action_reports_transient_com_error(
    monkeypatch,
) -> None:
    main_window = Mock()
    search_edit = Mock()
    main_window.descendants.return_value = [search_edit]
    result_list = Mock()
    match = Mock()
    match.window_text.return_value = "我爱我家"
    match.class_name.return_value = "mmui::SearchContentCellView"
    result_list.children.return_value = [match]
    main_window.child_window.return_value.wait.return_value = result_list
    main_window.child_window.return_value.window_text.return_value = "我爱我家"
    tools = Mock()
    tools.is_group_chat.return_value = True
    adapter = _adapter(monkeypatch, main_window, tools)
    legacy = Mock()
    legacy.DoDefaultAction.side_effect = RuntimeError("事件无法调用任何订户")
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.uia_defs.get_elem_interface",
        Mock(return_value=legacy),
    )

    adapter.validate_target("我爱我家")

    match.click_input.assert_called_once_with()


def test_target_details_capture_stable_identity_before_switching_chat(
    monkeypatch,
) -> None:
    main_window = Mock()
    search_edit = Mock()
    main_window.descendants.return_value = [search_edit]
    result_list = Mock()
    match = Mock()
    match.window_text.return_value = "我爱我家"
    match.class_name.return_value = "mmui::SearchContentCellView"
    match.element_info.runtime_id = None
    match.element_info.handle = None
    result_list.children.return_value = [match]
    main_window.child_window.return_value.wait.return_value = result_list
    main_window.child_window.return_value.window_text.return_value = "我爱我家"
    tools = Mock()
    tools.is_group_chat.return_value = True
    adapter = _adapter(monkeypatch, main_window, tools)
    switched = False

    def rectangle():
        if switched:
            raise RuntimeError(-2147220991, "事件无法调用任何订户")
        return SimpleNamespace(left=10, top=20, right=30, bottom=40)

    def switch_chat() -> None:
        nonlocal switched
        switched = True

    match.rectangle.side_effect = rectangle
    legacy = Mock()
    legacy.DoDefaultAction.side_effect = switch_chat
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.uia_defs.get_elem_interface",
        Mock(return_value=legacy),
    )

    validation = adapter.validate_target_details("我爱我家")

    assert validation.display_name == "我爱我家"
    assert validation.stable_key == repr((10, 20, 30, 40, "我爱我家"))


def test_target_validation_retries_transient_uia_event_error(monkeypatch) -> None:
    adapter = PyWeixinAdapter(runtime_root=Mock())
    expected = (Mock(), Mock())
    validate_once = Mock(
        side_effect=[
            RuntimeError(-2147220991, "事件无法调用任何订户"),
            expected,
        ]
    )
    monkeypatch.setattr(adapter, "_validate_target_once", validate_once)
    monkeypatch.setattr("xingqiu_forwarder.wechat.time.sleep", Mock())

    assert adapter._validate_target("测试群", require_group=True) is expected
    assert validate_once.call_count == 2


def test_repeated_transient_uia_event_error_has_actionable_message(monkeypatch) -> None:
    adapter = PyWeixinAdapter(runtime_root=Mock())
    validate_once = Mock(
        side_effect=RuntimeError(-2147220991, "事件无法调用任何订户")
    )
    monkeypatch.setattr(adapter, "_validate_target_once", validate_once)
    monkeypatch.setattr("xingqiu_forwarder.wechat.time.sleep", Mock())

    with pytest.raises(WechatError, match="微信界面暂时无法响应"):
        adapter._validate_target("测试群", require_group=True)

    assert validate_once.call_count == adapter.TARGET_VALIDATION_ATTEMPTS


@pytest.mark.parametrize(
    "message",
    [
        _Message("图片\n发送中断"),
        _Message("图片", ("重新发送",)),
        _Message("Image", ("Retry",)),
    ],
)
def test_detects_wechat_send_failure_indicators(message) -> None:
    assert PyWeixinAdapter._has_send_failure(message) is True


def test_does_not_treat_normal_image_bubble_as_failure() -> None:
    assert PyWeixinAdapter._has_send_failure(_Message("图片")) is False


def test_prefers_explicit_retry_button_over_failed_bubble() -> None:
    message = _Message("发送失败 图片", ("重新发送",))

    assert PyWeixinAdapter._failure_retry_control(message) is message._children[0]


def test_send_file_rejects_non_pdf_before_controlling_wechat(
    tmp_path: Path,
) -> None:
    text_file = tmp_path / "report.txt"
    text_file.write_text("not a pdf", encoding="utf-8")
    adapter = PyWeixinAdapter(runtime_root=Mock())

    with pytest.raises(ValueError, match="PDF"):
        adapter.send_file("测试群", text_file, lambda: False)


def _post_click_adapter(monkeypatch, tmp_path):
    image = tmp_path / "test.png"
    image.write_bytes(b"png")
    adapter = PyWeixinAdapter(runtime_root=Mock())
    main_window = Mock()
    current_chat = Mock()
    current_chat.window_text.return_value = "文件传输助手"
    edit = Mock()
    edit.exists.return_value = True
    chat_list = Mock()
    send_button = Mock()
    send_button.exists.return_value = True
    send_button.click_input.side_effect = RuntimeError("事件无法调用任何订户")
    locator = SimpleNamespace(
        CurrentChatNameText={"key": "chat"},
        CurrentChatEdit={"key": "edit"},
        FriendChatList={"key": "list"},
        SendButton={"key": "send"},
    )
    main_window.child_window.side_effect = lambda **kwargs: {
        "chat": current_chat,
        "edit": edit,
        "list": chat_list,
        "send": send_button,
    }[kwargs["key"]]
    tools = Mock()
    settings = Mock()
    monkeypatch.setattr(adapter, "validate_target", Mock(return_value=main_window))
    monkeypatch.setattr(
        adapter,
        "_imports",
        lambda: (Mock(), settings, tools, locator, locator, locator, locator, locator, locator),
    )
    monkeypatch.setattr(adapter, "_latest_message_identity", Mock(return_value=(1,)))
    monkeypatch.setattr(adapter, "_copy_file_to_clipboard_verified", Mock())
    return adapter, image, main_window


def test_send_click_com_error_is_verified_before_reporting_failure(
    monkeypatch, tmp_path
) -> None:
    adapter, image, main_window = _post_click_adapter(monkeypatch, tmp_path)
    verify = Mock()
    monkeypatch.setattr(adapter, "_verify_new_message_sent", verify)

    adapter.send_image("文件传输助手", image, lambda: False, require_group=False)

    verify.assert_called_once()
    main_window.child_window.assert_called()


def test_send_image_focuses_current_chat_before_paste(monkeypatch, tmp_path) -> None:
    adapter, image, main_window = _post_click_adapter(monkeypatch, tmp_path)
    monkeypatch.setattr(adapter, "_verify_new_message_sent", Mock())

    adapter.send_image("文件传输助手", image, lambda: False, require_group=False)

    edit = main_window.child_window(key="edit")
    assert edit.method_calls[:4] == [
        call.exists(timeout=5),
        call.click_input(),
        call.set_focus(),
        call.set_text(""),
    ]
    edit.type_keys.assert_called_once_with("^v")


def test_send_image_stops_before_paste_when_clipboard_is_not_target(
    monkeypatch, tmp_path
) -> None:
    adapter, image, main_window = _post_click_adapter(monkeypatch, tmp_path)
    adapter._copy_file_to_clipboard_verified.side_effect = WechatError(
        "目标图片未成功写入剪贴板"
    )

    with pytest.raises(WechatError, match="目标图片未成功写入剪贴板"):
        adapter.send_image("文件传输助手", image, lambda: False, require_group=False)

    edit = main_window.child_window(key="edit")
    edit.type_keys.assert_not_called()
    main_window.child_window(key="send").click_input.assert_not_called()


def test_copy_file_to_clipboard_waits_for_exact_target(monkeypatch, tmp_path) -> None:
    image = (tmp_path / "target.png").resolve()
    image.write_bytes(b"png")
    adapter = PyWeixinAdapter(runtime_root=Mock())
    write_clipboard = Mock()
    monkeypatch.setattr(adapter, "_write_file_to_clipboard", write_clipboard)
    monkeypatch.setattr(
        adapter,
        "_clipboard_file_paths",
        Mock(side_effect=[((tmp_path / "old.txt").resolve(),), (image,)]),
    )

    adapter._copy_file_to_clipboard_verified(image, lambda: False)

    write_clipboard.assert_called_once_with(image)


def test_file_drop_payload_has_exact_double_wide_null_terminator(tmp_path) -> None:
    image = (tmp_path / "target.png").resolve()

    payload = PyWeixinAdapter._file_drop_payload(image)

    header_size = int.from_bytes(payload[:4], "little")
    assert header_size == 20
    assert payload[header_size:].decode("utf-16-le") == f"{image}\0\0"
    assert payload.endswith(b"\0\0\0\0")


def test_copy_file_to_clipboard_rejects_stale_content(monkeypatch, tmp_path) -> None:
    image = (tmp_path / "target.png").resolve()
    image.write_bytes(b"png")
    adapter = PyWeixinAdapter(runtime_root=Mock())
    adapter.CLIPBOARD_VERIFY_TIMEOUT_SECONDS = 0
    monkeypatch.setattr(adapter, "_write_file_to_clipboard", Mock())
    monkeypatch.setattr(
        adapter,
        "_clipboard_file_paths",
        Mock(return_value=((tmp_path / "old.txt").resolve(),)),
    )

    with pytest.raises(WechatError, match="当前剪贴板内容不会被发送"):
        adapter._copy_file_to_clipboard_verified(image, lambda: False)


def test_copy_file_to_clipboard_retries_when_clipboard_is_busy(monkeypatch, tmp_path) -> None:
    image = (tmp_path / "target.png").resolve()
    image.write_bytes(b"png")
    adapter = PyWeixinAdapter(runtime_root=Mock())
    adapter.CLIPBOARD_VERIFY_TIMEOUT_SECONDS = 1.0
    write_clipboard = Mock(side_effect=[RuntimeError("busy"), None])
    monkeypatch.setattr(adapter, "_write_file_to_clipboard", write_clipboard)
    monkeypatch.setattr(
        adapter,
        "_clipboard_file_paths",
        Mock(side_effect=[(), (), (), (), (), (image,)]),
    )
    clock = [0.0]
    monkeypatch.setattr("xingqiu_forwarder.wechat.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.time.sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )

    adapter._copy_file_to_clipboard_verified(image, lambda: False)

    assert write_clipboard.call_count == 2


def test_post_click_verification_error_becomes_uncertain(monkeypatch, tmp_path) -> None:
    adapter, image, _main_window = _post_click_adapter(monkeypatch, tmp_path)
    monkeypatch.setattr(
        adapter,
        "_verify_new_message_sent",
        Mock(side_effect=RuntimeError("COM 树暂不可用")),
    )

    with pytest.raises(WechatSendUncertain, match="不会自动重复发送"):
        adapter.send_image("文件传输助手", image, lambda: False, require_group=False)


def test_red_failure_is_retried_before_reporting_success(monkeypatch) -> None:
    adapter = PyWeixinAdapter(runtime_root=Mock())
    adapter.SEND_RESULT_TIMEOUT_SECONDS = 5.0
    adapter.SEND_STABILIZATION_SECONDS = 2.0
    adapter.RETRY_SETTLE_SECONDS = 0.0
    failed = _Message("发送失败 图片")
    success = _Message("图片")
    monkeypatch.setattr(
        adapter,
        "_latest_message",
        Mock(side_effect=[failed, *([success] * 20)]),
    )
    identities = {id(failed): ("failed",), id(success): ("success",)}
    monkeypatch.setattr(
        adapter,
        "_control_identity",
        Mock(side_effect=lambda value: identities[id(value)]),
    )
    clock = [0.0]
    monkeypatch.setattr("xingqiu_forwarder.wechat.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.time.sleep",
        lambda _seconds: clock.__setitem__(0, clock[0] + 0.8),
    )
    current_chat = Mock(window_text=Mock(return_value="文件传输助手"))
    main_window = Mock()
    main_window.child_window.return_value = current_chat

    adapter._verify_new_message_sent(
        main_window,
        Mock(),
        _Locator,
        "文件传输助手",
        ("old",),
        lambda: False,
    )

    failed.click_input.assert_called_once_with()
    assert adapter.last_retry_count == 1


def test_repeated_red_failure_stops_after_bounded_retries(monkeypatch) -> None:
    adapter = PyWeixinAdapter(runtime_root=Mock())
    adapter.SEND_RESULT_TIMEOUT_SECONDS = 2.0
    adapter.RETRY_SETTLE_SECONDS = 0.0
    failed = [_Message("发送失败 图片") for _ in range(3)]
    monkeypatch.setattr(adapter, "_latest_message", Mock(side_effect=failed))
    identities = {id(value): (index,) for index, value in enumerate(failed)}
    monkeypatch.setattr(
        adapter,
        "_control_identity",
        Mock(side_effect=lambda value: identities[id(value)]),
    )
    clock = [0.0]
    monkeypatch.setattr("xingqiu_forwarder.wechat.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.time.sleep",
        lambda _seconds: clock.__setitem__(0, clock[0] + 0.8),
    )
    current_chat = Mock(window_text=Mock(return_value="文件传输助手"))
    main_window = Mock()
    main_window.child_window.return_value = current_chat

    with pytest.raises(WechatError, match="连续 3 次发送失败"):
        adapter._verify_new_message_sent(
            main_window,
            Mock(),
            _Locator,
            "文件传输助手",
            ("old",),
            lambda: False,
        )

    for message in failed[:2]:
        message.click_input.assert_called_once_with()


def test_stable_new_bubble_waits_for_confirmation_window(monkeypatch) -> None:
    adapter = PyWeixinAdapter(runtime_root=Mock())
    adapter.SEND_RESULT_TIMEOUT_SECONDS = 5.0
    adapter.SEND_STABILIZATION_SECONDS = 2.0
    normal = _Message("图片")
    monkeypatch.setattr(adapter, "_latest_message", Mock(return_value=normal))
    monkeypatch.setattr(adapter, "_control_identity", Mock(return_value=("new",)))
    clock = [0.0]
    monkeypatch.setattr("xingqiu_forwarder.wechat.time.monotonic", lambda: clock[0])
    sleeps = []
    monkeypatch.setattr(
        "xingqiu_forwarder.wechat.time.sleep",
        lambda seconds: (sleeps.append(seconds), clock.__setitem__(0, clock[0] + 0.8)),
    )
    current_chat = Mock(window_text=Mock(return_value="文件传输助手"))
    main_window = Mock()
    main_window.child_window.return_value = current_chat

    adapter._verify_new_message_sent(
        main_window,
        Mock(),
        _Locator,
        "文件传输助手",
        ("old",),
        lambda: False,
    )

    assert len(sleeps) >= 2
