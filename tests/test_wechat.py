from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from pywinauto.timings import TimeoutError as PywinautoTimeoutError

from xingqiu_forwarder.wechat import (
    PyWeixinAdapter,
    WechatEnvironment,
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
        self._children = [Mock(window_text=Mock(return_value=name), element_info=_ElementInfo(name)) for name in child_names]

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


def test_post_click_verification_error_becomes_uncertain(monkeypatch, tmp_path) -> None:
    adapter, image, _main_window = _post_click_adapter(monkeypatch, tmp_path)
    monkeypatch.setattr(
        adapter,
        "_verify_new_message_sent",
        Mock(side_effect=RuntimeError("COM 树暂不可用")),
    )

    with pytest.raises(WechatSendUncertain, match="不会自动重复发送"):
        adapter.send_image("文件传输助手", image, lambda: False, require_group=False)
