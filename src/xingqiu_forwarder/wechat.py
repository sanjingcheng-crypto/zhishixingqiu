from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import psutil
import pythoncom
import win32gui
from pywinauto import Desktop, uia_defines as uia_defs
from pywinauto.timings import TimeoutError as PywinautoTimeoutError, wait_until

from .paths import installation_root
from .models import TargetType


class WechatError(RuntimeError):
    pass


class WechatNotVisible(WechatError):
    pass


class WechatNotRunning(WechatError):
    pass


class WechatTargetNotFound(WechatError):
    pass


class WechatDuplicateTarget(WechatError):
    pass


class WechatTargetNotGroup(WechatError):
    pass


class WechatSendUncertain(WechatError):
    pass


class UserInterrupted(WechatError):
    def __init__(self, uncertain: bool) -> None:
        super().__init__("用户操作了鼠标或键盘，发送已暂停")
        self.uncertain = uncertain


@dataclass(frozen=True)
class WechatEnvironment:
    visible: bool
    running: bool
    version: str = ""
    language: str = ""


@dataclass(frozen=True)
class WechatTargetValidation:
    display_name: str
    target_type: TargetType
    stable_key: str


class PyWeixinAdapter:
    SEND_RESULT_TIMEOUT_SECONDS = 8.0
    SEND_FAILURE_LABELS = (
        "发送中断",
        "发送失败",
        "重新发送",
        "重试",
        "Send Interrupt",
        "Send failed",
        "Resend",
        "Retry",
    )

    def __init__(self, runtime_root: Path | None = None) -> None:
        self.runtime_root = runtime_root or self.discover_runtime()
        self.last_retry_count = 0

    @staticmethod
    def discover_runtime() -> Path:
        packaged = installation_root() / "vendor" / "pyweixin"
        development = Path(r"C:\Users\Administrator\.codex\skills\pyweixin-rpa\scripts")
        if packaged.is_dir():
            return packaged
        if development.is_dir():
            return development
        raise FileNotFoundError("未找到微信自动化组件")

    def _imports(self):
        runtime = str(self.runtime_root)
        if runtime not in sys.path:
            sys.path.insert(0, runtime)
        from pyweixin import Navigator, SystemSettings, Tools
        from pyweixin.Uielements import Buttons, Edits, Lists, Main_window, SideBar, Texts

        return Navigator, SystemSettings, Tools, Buttons, Edits, Lists, Main_window, SideBar, Texts

    def environment(self) -> WechatEnvironment:
        running = any(
            (process.info.get("name") or "").lower() == "weixin.exe"
            for process in psutil.process_iter(["name"])
        )
        pythoncom.CoInitialize()
        hwnd = win32gui.FindWindow("Qt51514QWindowIcon", "微信")
        if not hwnd:
            hwnd = win32gui.FindWindow("Qt51514QWindowIcon", "Weixin")
        if not hwnd:
            return WechatEnvironment(False, running)
        main_window = Desktop(backend="uia").window(handle=hwnd)
        visible = "mmui" in main_window.class_name()
        if not visible:
            return WechatEnvironment(False, running)
        _navigator, _settings, tools, *_rest = self._imports()
        try:
            info = tools.about_weixin()
        except Exception:
            info = {}
        return WechatEnvironment(
            True,
            running,
            str(info.get("版本", "")),
            str(info.get("语言", "简体中文")),
        )

    @staticmethod
    def _select_conversation_search(search_edits):
        candidates = [
            edit
            for edit in search_edits
            if edit.is_visible() and edit.is_enabled()
        ]
        if not candidates:
            raise WechatNotVisible("微信会话搜索框不可见")
        return min(
            candidates,
            key=lambda edit: (edit.rectangle().left, edit.rectangle().top),
        )

    def validate_target(self, target: str, require_group: bool = True):
        main_window, _validation = self._validate_target(target, require_group=require_group)
        return main_window

    def validate_target_details(self, target: str) -> WechatTargetValidation:
        _main_window, validation = self._validate_target(target, require_group=None)
        return validation

    def _validate_target(self, target: str, require_group: bool | None):
        name = target.strip()
        if not name:
            raise ValueError("微信群或好友名称不能为空")
        if require_group is None and name == "文件传输助手":
            raise WechatError("文件传输助手不能作为正式发送目标")
        environment = self.environment()
        if not environment.running:
            raise WechatNotRunning("微信未启动")
        if not environment.visible:
            raise WechatNotVisible("微信未登录或 UI 树不可见")
        if environment.language and environment.language != "简体中文":
            raise WechatError("第一版只支持简体中文微信")

        Navigator, _SystemSettings, Tools, _Buttons, _Edits, Lists, Main_window, SideBar, Texts = self._imports()
        main_window = Navigator.open_weixin(is_maximize=False)
        main_window.child_window(**SideBar.Weixin).click_input()
        search_edits = main_window.descendants(**Main_window.Search)
        if not search_edits:
            raise WechatNotVisible("微信搜索框不可见")
        search_edit = self._select_conversation_search(search_edits)
        search_edit.click_input()
        search_edit.set_text(name)
        try:
            search_results = main_window.child_window(**Lists.SearchResult).wait(
                wait_for="ready", timeout=5
            )
        except Exception as error:
            raise WechatTargetNotFound(f"未找到：{name}") from error
        matches = []
        for item in search_results.children(control_type="ListItem"):
            text = item.window_text()
            if text != name:
                continue
            if item.class_name() == "mmui::SearchContentCellView":
                matches.append(item)
            elif require_group is not True and item.class_name() in {
                "mmui::XTableCell",
            }:
                matches.append(item)
        if not matches:
            raise WechatTargetNotFound(f"未找到：{name}")
        if len(matches) > 1:
            raise WechatDuplicateTarget(f"存在多个同名聊天：{name}")
        main_window.set_focus()
        legacy = uia_defs.get_elem_interface(
            matches[0].element_info.element,
            "LegacyIAccessible",
        )
        action_error: Exception | None = None
        try:
            legacy.DoDefaultAction()
        except Exception as error:
            # WeChat occasionally reports a COM event-subscriber failure after
            # it has already switched chats. A normal click is a safe fallback;
            # the chat title check below remains the source of truth.
            action_error = error
            try:
                matches[0].click_input()
            except Exception:
                pass
        current_chat = main_window.child_window(**Texts.CurrentChatNameText)
        try:
            current_name = wait_until(
                timeout=10,
                retry_interval=0.1,
                func=current_chat.window_text,
                value=name,
            )
        except PywinautoTimeoutError:
            current_name = current_chat.window_text()
        if current_name != name:
            raise WechatError(
                f"目标校验失败：期望 {name}，实际 {current_name}"
            ) from action_error
        is_group = bool(Tools.is_group_chat(main_window))
        if require_group is True and not is_group:
            raise WechatTargetNotGroup(f"目标不是微信群：{name}")
        stable_key = repr(self._control_identity(matches[0]))
        return main_window, WechatTargetValidation(
            display_name=name,
            target_type=TargetType.GROUP if is_group else TargetType.PERSON,
            stable_key=stable_key,
        )

    def send_image(
        self,
        target: str,
        image_path: Path,
        input_changed: Callable[[], bool],
        require_group: bool = True,
    ) -> None:
        resolved = image_path.resolve(strict=True)
        if resolved.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("只允许发送图片文件")
        self._send_path(
            target,
            resolved,
            input_changed=input_changed,
            require_group=require_group,
            content_label="图片",
        )

    def send_file(
        self,
        target: str,
        file_path: Path,
        input_changed: Callable[[], bool],
        require_group: bool = True,
    ) -> None:
        resolved = file_path.resolve(strict=True)
        if resolved.suffix.lower() != ".pdf":
            raise ValueError("只允许发送 PDF 文件")
        self._send_path(
            target,
            resolved,
            input_changed=input_changed,
            require_group=require_group,
            content_label="PDF 文件",
        )

    def _send_path(
        self,
        target: str,
        resolved: Path,
        *,
        input_changed: Callable[[], bool],
        require_group: bool,
        content_label: str,
    ) -> None:
        self.last_retry_count = 0
        if input_changed():
            raise UserInterrupted(uncertain=False)
        main_window = self.validate_target(target, require_group=require_group)
        if input_changed():
            raise UserInterrupted(uncertain=False)

        _Navigator, SystemSettings, Tools, Buttons, Edits, Lists, _MainWindow, _SideBar, Texts = self._imports()
        current_name = main_window.child_window(**Texts.CurrentChatNameText).window_text()
        if current_name != target:
            raise WechatError("发送前目标群名称发生变化")
        if require_group and not Tools.is_group_chat(main_window):
            raise WechatTargetNotGroup(f"发送前目标已不是群聊：{target}")
        if not require_group and target != "文件传输助手" and Tools.is_group_chat(main_window):
            raise WechatError(f"发送前目标类型已从个人变为群聊：{target}")
        edit = main_window.child_window(**Edits.CurrentChatEdit)
        if not edit.exists(timeout=5):
            raise WechatError("微信消息输入框不可用")
        edit.set_text("")
        chat_list = main_window.child_window(**Lists.FriendChatList)
        previous_identity = self._latest_message_identity(chat_list)
        SystemSettings.copy_files_to_clipboard([str(resolved)])
        edit.type_keys("^v")
        if input_changed():
            raise UserInterrupted(uncertain=False)
        send_button = main_window.child_window(**Buttons.SendButton)
        if not send_button.exists(timeout=10):
            raise WechatError(f"粘贴{content_label}后没有找到微信发送按钮")
        if input_changed():
            raise UserInterrupted(uncertain=False)
        click_error: Exception | None = None
        try:
            send_button.click_input()
        except Exception as error:
            # WeChat may raise a COM event-subscriber error after the click has
            # already sent the attachment. Continue with observable result
            # verification instead of misreporting a definite failure.
            click_error = error
        if input_changed():
            raise UserInterrupted(uncertain=True)
        try:
            self._verify_new_message_sent(
                main_window,
                chat_list,
                Texts,
                target,
                previous_identity,
                input_changed,
            )
        except WechatSendUncertain:
            raise
        except Exception as error:
            raise WechatSendUncertain(
                "已点击微信发送，但程序无法确认最终结果；不会自动重复发送"
            ) from (click_error or error)

    def _verify_new_message_sent(
        self,
        main_window,
        chat_list,
        texts,
        target: str,
        previous_identity,
        input_changed: Callable[[], bool],
    ) -> None:
        deadline = time.monotonic() + self.SEND_RESULT_TIMEOUT_SECONDS
        new_message = None
        while time.monotonic() < deadline:
            if input_changed():
                raise UserInterrupted(uncertain=True)
            try:
                current_name = main_window.child_window(
                    **texts.CurrentChatNameText
                ).window_text()
            except Exception:
                time.sleep(0.2)
                continue
            if current_name != target:
                raise WechatSendUncertain("发送后当前聊天发生变化，发送结果待确认")
            candidate = self._latest_message(chat_list)
            if candidate is not None and self._control_identity(candidate) != previous_identity:
                new_message = candidate
                if self._has_send_failure(candidate):
                    self._retry_failed_new_message(
                        main_window,
                        chat_list,
                        texts,
                        target,
                        candidate,
                        input_changed,
                    )
                    return
            time.sleep(0.2)
        if new_message is None:
            raise WechatSendUncertain("点击发送后未检测到新的消息气泡，发送结果待确认")
        if self._has_send_failure(new_message):
            self._retry_failed_new_message(
                main_window,
                chat_list,
                texts,
                target,
                new_message,
                input_changed,
            )

    def _retry_failed_new_message(
        self,
        main_window,
        chat_list,
        texts,
        target: str,
        message,
        input_changed: Callable[[], bool],
    ) -> None:
        current_message = message
        for attempt in range(1, 4):
            stable_until = time.monotonic() + 2.0
            while time.monotonic() < stable_until:
                if input_changed():
                    raise UserInterrupted(uncertain=True)
                current_name = main_window.child_window(**texts.CurrentChatNameText).window_text()
                if current_name != target:
                    raise WechatSendUncertain("自动重发前当前聊天发生变化，发送结果待确认")
                latest = self._latest_message(chat_list)
                if latest is None or self._control_identity(latest) != self._control_identity(current_message):
                    raise WechatSendUncertain("无法确认红色感叹号属于本次消息，未自动点击")
                time.sleep(0.1)
            retry_control = self._failure_retry_control(current_message)
            if retry_control is None:
                raise WechatSendUncertain("检测到本次消息发送失败，但无法可靠定位重发按钮")
            if input_changed():
                raise UserInterrupted(uncertain=True)
            try:
                retry_control.click_input()
            except Exception as error:
                raise WechatSendUncertain("本次消息重发按钮无法安全点击") from error
            self.last_retry_count = attempt
            deadline = time.monotonic() + self.SEND_RESULT_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if input_changed():
                    raise UserInterrupted(uncertain=True)
                current_name = main_window.child_window(**texts.CurrentChatNameText).window_text()
                if current_name != target:
                    raise WechatSendUncertain("自动重发后当前聊天发生变化，发送结果待确认")
                latest = self._latest_message(chat_list)
                if latest is not None:
                    current_message = latest
                    if not self._has_send_failure(current_message):
                        return
                time.sleep(0.2)
        raise WechatError("本次消息连续 3 次仍显示发送失败，已停止该目标")

    @classmethod
    def _failure_retry_control(cls, message):
        candidates = [message]
        try:
            candidates.extend(message.descendants())
        except Exception:
            pass
        for control in candidates:
            values: list[str] = []
            try:
                values.append(str(control.window_text() or ""))
                values.append(str(getattr(control.element_info, "name", "") or ""))
            except Exception:
                continue
            combined = "\n".join(values).casefold()
            if any(label.casefold() in combined for label in cls.SEND_FAILURE_LABELS):
                return control
        return None

    @classmethod
    def _has_send_failure(cls, message) -> bool:
        values: list[str] = []
        try:
            values.append(str(message.window_text() or ""))
        except Exception:
            pass
        try:
            for child in message.descendants():
                values.append(str(child.window_text() or ""))
                values.append(str(getattr(child.element_info, "name", "") or ""))
        except Exception:
            pass
        combined = "\n".join(values)
        return any(label.casefold() in combined.casefold() for label in cls.SEND_FAILURE_LABELS)

    @classmethod
    def _latest_message_identity(cls, chat_list):
        latest = cls._latest_message(chat_list)
        return None if latest is None else cls._control_identity(latest)

    @staticmethod
    def _latest_message(chat_list):
        try:
            if not chat_list.exists(timeout=1):
                return None
            messages = chat_list.children(control_type="ListItem")
        except Exception:
            return None
        return messages[-1] if messages else None

    @staticmethod
    def _control_identity(control):
        info = control.element_info
        runtime_id = getattr(info, "runtime_id", None)
        if isinstance(runtime_id, (tuple, list)) and runtime_id:
            return tuple(runtime_id)
        handle = getattr(info, "handle", None)
        if isinstance(handle, int) and handle:
            return ("handle", int(handle))
        rectangle = control.rectangle()
        return (rectangle.left, rectangle.top, rectangle.right, rectangle.bottom, control.window_text())
