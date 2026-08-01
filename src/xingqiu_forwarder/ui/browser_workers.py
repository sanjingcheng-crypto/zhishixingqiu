from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from ..browser import BrowserLoginRequired, KnowledgePlanetBrowser, WebIdentity
from ..zsxq_cli import ZsxqCli, ZsxqIdentity


@dataclass(frozen=True)
class UnifiedLoginResult:
    skill_identity: ZsxqIdentity
    web_identity: WebIdentity | None


class BrowserLoginThread(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        browser: KnowledgePlanetBrowser,
        group_id: str,
        *,
        force_relogin: bool = False,
    ) -> None:
        super().__init__()
        self.browser = browser
        self.group_id = group_id
        self.force_relogin = force_relogin

    def run(self) -> None:
        try:
            identity = self.browser.login_interactive(
                self.group_id,
                force_relogin=self.force_relogin,
            )
        except Exception as error:
            self.failed.emit(str(error))
            return
        self.succeeded.emit(identity)


class UnifiedLoginThread(QThread):
    progress = Signal(str)
    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(
        self,
        browser: KnowledgePlanetBrowser,
        cli: ZsxqCli,
        group_id: str = "",
        *,
        force_web_relogin: bool = False,
        switch_account: bool = False,
        previous_user_id: str = "",
    ) -> None:
        super().__init__()
        self.browser = browser
        self.cli = cli
        self.group_id = group_id
        self.force_web_relogin = force_web_relogin
        self.switch_account = switch_account
        self.previous_user_id = previous_user_id

    def run(self) -> None:
        try:
            if self.switch_account:
                self.progress.emit("正在退出原知识星球授权")
                self.cli.logout()
                skill_identity = None
            else:
                try:
                    skill_identity = self.cli.auth_status()
                    self.progress.emit(f"Skill 已授权：{skill_identity.name}")
                except Exception:
                    skill_identity = None
            if skill_identity is None:
                attempts = 2 if self.switch_account and self.previous_user_id else 1
                for attempt in range(attempts):
                    self.progress.emit("请在专用浏览器登录并同意 Skill 授权")
                    device = self.cli.begin_device_authorization()
                    skill_identity = self.browser.authorize_skill_oauth(
                        device.verification_uri_complete,
                        lambda device_code=device.device_code: self.cli.finish_device_authorization(
                            device_code
                        ),
                        force_relogin=self.switch_account,
                    )
                    if skill_identity.user_id != self.previous_user_id:
                        break
                    self.cli.logout()
                    if attempt + 1 < attempts:
                        self.progress.emit(
                            "仍是原账号，正在重新打开一次全新的授权窗口"
                        )
                if (
                    self.switch_account
                    and self.previous_user_id
                    and skill_identity.user_id == self.previous_user_id
                ):
                    raise RuntimeError(
                        "仍检测到原知识星球账号；请在授权页面切换到新账号后重试"
                    )
            web_identity = None
            if self.group_id:
                self.progress.emit("正在验证同一浏览器的星球访问权限")
                if self.force_web_relogin:
                    self.progress.emit("请在专用浏览器重新登录正确账号")
                    web_identity = self.browser.login_interactive(
                        self.group_id,
                        force_relogin=True,
                    )
                else:
                    try:
                        web_identity = self.browser.check_login(self.group_id)
                    except BrowserLoginRequired:
                        self.progress.emit("网页登录已失效，请在专用浏览器重新登录")
                        web_identity = self.browser.login_interactive(
                            self.group_id,
                            force_relogin=False,
                        )
        except Exception as error:
            self.failed.emit(error)
            return
        self.succeeded.emit(UnifiedLoginResult(skill_identity, web_identity))
