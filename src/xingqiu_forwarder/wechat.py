from __future__ import annotations

import os
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import psutil
import pythoncom
import win32clipboard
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
    TARGET_VALIDATION_ATTEMPTS = 3
    TARGET_VALIDATION_RETRY_SECONDS = 0.4
    TRANSIENT_UIA_EVENT_HRESULT = -2147220991
    SEND_RESULT_TIMEOUT_SECONDS = 15.0
    # WeChat can display a new attachment bubble and a loading ring before its
    # upload finishes; keep observing long enough for delayed failure markers
    # and the loading state to settle.
    SEND_STABILIZATION_SECONDS = 8.0
    # A red failure marker is definitive, so a bounded retry is safe. Keep
    # retries below the point where a transient UI state could create duplicates.
    MAX_AUTOMATIC_RETRIES = 2
    RETRY_SETTLE_SECONDS = 2.0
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
    SEND_RETRY_LABELS = ("重新发送", "重试", "Resend", "Retry")
    CLIPBOARD_VERIFY_TIMEOUT_SECONDS = 2.0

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
        for attempt in range(1, self.TARGET_VALIDATION_ATTEMPTS + 1):
            try:
                return self._validate_target_once(target, require_group)
            except Exception as error:
                if not self._is_transient_uia_event_error(error):
                    raise
                if attempt >= self.TARGET_VALIDATION_ATTEMPTS:
                    raise WechatError(
                        "微信界面暂时无法响应，请保持微信窗口可见后重试"
                    ) from error
                time.sleep(self.TARGET_VALIDATION_RETRY_SECONDS)
        raise AssertionError("unreachable")

    @classmethod
    def _is_transient_uia_event_error(cls, error: Exception) -> bool:
        hresult = getattr(error, "hresult", None)
        if hresult is None and error.args:
            hresult = error.args[0]
        return hresult == cls.TRANSIENT_UIA_EVENT_HRESULT

    def _validate_target_once(self, target: str, require_group: bool | None):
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
        stable_key = repr(self._control_identity(matches[0]))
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

        _Navigator, _SystemSettings, Tools, Buttons, Edits, Lists, _MainWindow, _SideBar, Texts = self._imports()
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
        edit.click_input()
        edit.set_focus()
        edit.set_text("")
        chat_list = main_window.child_window(**Lists.FriendChatList)
        previous_identity = self._latest_message_identity(chat_list)
        self._copy_file_to_clipboard_verified(
            resolved,
            input_changed,
        )
        current_name = main_window.child_window(**Texts.CurrentChatNameText).window_text()
        if current_name != target:
            raise WechatError("粘贴前当前聊天已发生变化")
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
        except WechatError:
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
        new_identity = None
        stable_since = None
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
            candidate_identity = (
                None if candidate is None else self._control_identity(candidate)
            )
            if candidate is not None and candidate_identity != previous_identity:
                if self._has_send_failure(candidate):
                    self._retry_failed_new_message(
                        main_window,
                        chat_list,
                        texts,
                        target,
                        candidate,
                        previous_identity,
                        input_changed,
                    )
                    return
                now = time.monotonic()
                if candidate_identity != new_identity:
                    new_identity = candidate_identity
                    stable_since = now
                elif (
                    stable_since is not None
                    and now - stable_since >= self.SEND_STABILIZATION_SECONDS
                ):
                    return
            elif new_identity is not None:
                new_identity = None
                stable_since = None
            time.sleep(0.2)
        if new_identity is None:
            raise WechatSendUncertain("点击发送后未检测到新的消息气泡，发送结果待确认")
        raise WechatSendUncertain(
            "新的消息气泡未能稳定确认发送成功；不会自动重试"
        )

    def _copy_file_to_clipboard_verified(
        self,
        resolved: Path,
        input_changed: Callable[[], bool],
    ) -> None:
        """Do not paste until the clipboard is confirmed to contain this file."""
        expected = resolved.resolve()
        deadline = time.monotonic() + self.CLIPBOARD_VERIFY_TIMEOUT_SECONDS
        next_copy_at = 0.0
        while True:
            if input_changed():
                raise UserInterrupted(uncertain=False)
            now = time.monotonic()
            if now >= next_copy_at:
                try:
                    self._write_file_to_clipboard(resolved)
                except Exception:
                    # Clipboard ownership is transient on Windows; retry until
                    # the bounded verification deadline instead of failing on
                    # the first busy attempt.
                    pass
                next_copy_at = now + 0.2
            if self._clipboard_file_paths() == (expected,):
                return
            if now >= deadline:
                raise WechatError(
                    "目标图片未成功写入剪贴板，已停止粘贴；当前剪贴板内容不会被发送"
                )
            time.sleep(0.05)

    @staticmethod
    def _file_drop_payload(resolved: Path) -> bytes:
        header_size = struct.calcsize("<IiiII")
        header = struct.pack("<IiiII", header_size, 0, 0, 0, 1)
        file_list = f"{resolved}\0\0".encode("utf-16-le")
        return header + file_list

    @classmethod
    def _write_file_to_clipboard(cls, resolved: Path) -> None:
        payload = cls._file_drop_payload(resolved)
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_HDROP, payload)
        finally:
            win32clipboard.CloseClipboard()

    @staticmethod
    def _clipboard_file_paths() -> tuple[Path, ...]:
        try:
            win32clipboard.OpenClipboard()
            if not win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_HDROP):
                return ()
            values = win32clipboard.GetClipboardData(win32clipboard.CF_HDROP)
            if isinstance(values, str):
                values = (values,)
            return tuple(Path(str(value)).resolve() for value in values)
        except Exception:
            return ()
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:
                pass

    def _retry_failed_new_message(
        self,
        main_window,
        chat_list,
        texts,
        target: str,
        message,
        previous_identity,
        input_changed: Callable[[], bool],
    ) -> None:
        current_message = message
        for attempt in range(1, self.MAX_AUTOMATIC_RETRIES + 1):
            settle_until = time.monotonic() + self.RETRY_SETTLE_SECONDS
            message_identity = self._control_identity(current_message)
            while time.monotonic() < settle_until:
                if input_changed():
                    raise UserInterrupted(uncertain=True)
                current_name = main_window.child_window(
                    **texts.CurrentChatNameText
                ).window_text()
                if current_name != target:
                    raise WechatSendUncertain(
                        "自动重试前当前聊天发生变化，发送结果待确认"
                    )
                latest = self._latest_message(chat_list)
                if latest is None or self._control_identity(latest) != message_identity:
                    raise WechatSendUncertain(
                        "无法确认红色感叹号属于本次消息，未自动重试"
                    )
                time.sleep(0.1)
            retry_control = self._failure_retry_control(current_message)
            if retry_control is None:
                raise WechatSendUncertain(
                    "检测到本次消息发送失败，但无法可靠定位重试操作"
                )
            if input_changed():
                raise UserInterrupted(uncertain=True)
            try:
                retry_control.click_input()
            except Exception as error:
                raise WechatSendUncertain(
                    "本次消息重试操作无法安全执行"
                ) from error
            self.last_retry_count = attempt
            deadline = time.monotonic() + self.SEND_RESULT_TIMEOUT_SECONDS
            success_identity = None
            stable_since = None
            while time.monotonic() < deadline:
                if input_changed():
                    raise UserInterrupted(uncertain=True)
                current_name = main_window.child_window(
                    **texts.CurrentChatNameText
                ).window_text()
                if current_name != target:
                    raise WechatSendUncertain(
                        "自动重试后当前聊天发生变化，发送结果待确认"
                    )
                latest = self._latest_message(chat_list)
                if latest is None:
                    time.sleep(0.2)
                    continue
                latest_identity = self._control_identity(latest)
                if latest_identity == previous_identity:
                    time.sleep(0.2)
                    continue
                if self._has_send_failure(latest):
                    current_message = latest
                    break
                now = time.monotonic()
                if latest_identity != success_identity:
                    success_identity = latest_identity
                    stable_since = now
                elif (
                    stable_since is not None
                    and now - stable_since >= self.SEND_STABILIZATION_SECONDS
                ):
                    return
                time.sleep(0.2)
            else:
                raise WechatSendUncertain(
                    "自动重试后未能稳定确认发送成功；发送结果待确认"
                )
        raise WechatError(
            f"本次消息连续 {self.MAX_AUTOMATIC_RETRIES + 1} 次发送失败，已停止该目标"
        )

    @classmethod
    def _failure_retry_control(cls, message):
        candidates = [message]
        try:
            candidates.extend(message.descendants())
        except Exception:
            pass
        # Prefer an explicit retry button when WeChat exposes one. Some
        # versions expose only the failed bubble, which remains the fallback.
        for control in candidates:
            values: list[str] = []
            try:
                values.append(str(control.window_text() or ""))
                values.append(str(getattr(control.element_info, "name", "") or ""))
            except Exception:
                continue
            combined = "\n".join(values).casefold()
            if any(label.casefold() in combined for label in cls.SEND_RETRY_LABELS):
                return control
        if candidates:
            control = candidates[0]
            values = [str(control.window_text() or "")]
            try:
                values.append(str(getattr(control.element_info, "name", "") or ""))
            except Exception:
                pass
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
