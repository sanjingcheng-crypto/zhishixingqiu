from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable

from .browser import BrowserLoginRequired, KnowledgePlanetBrowser, WebIdentity
from .wechat import PyWeixinAdapter
from .zsxq_cli import ZsxqCli, ZsxqIdentity


class JobCancelled(RuntimeError):
    pass


class CancellationToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def checkpoint(self) -> None:
        if self.cancelled:
            raise JobCancelled("作业已取消")

    def accept_completed_critical_section(self) -> None:
        """A deferred cancellation cannot undo a critical section already committed."""
        self._event.clear()


@dataclass(frozen=True)
class UnifiedLoginResult:
    skill_identity: ZsxqIdentity
    web_identity: WebIdentity | None


class UnifiedLoginJob:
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
        self.browser = browser
        self.cli = cli
        self.group_id = group_id
        self.force_web_relogin = force_web_relogin
        self.switch_account = switch_account
        self.previous_user_id = previous_user_id

    def execute(
        self,
        cancellation: CancellationToken,
        progress: Callable[[str], None],
    ) -> UnifiedLoginResult:
        def external_call(operation):
            try:
                return operation()
            except Exception:
                if not self.switch_account:
                    cancellation.checkpoint()
                raise

        cancellation.checkpoint()
        if self.switch_account:
            progress("正在退出原知识星球授权")
            cancellation.checkpoint()
            self.cli.logout()
            skill_identity = None
        else:
            try:
                skill_identity = self.cli.auth_status()
                cancellation.checkpoint()
                progress(f"Skill 已授权：{skill_identity.name}")
            except JobCancelled:
                raise
            except Exception:
                skill_identity = None

        if skill_identity is None:
            attempts = 2 if self.switch_account and self.previous_user_id else 1
            for attempt in range(attempts):
                if not self.switch_account:
                    cancellation.checkpoint()
                progress("请在专用浏览器登录并同意 Skill 授权")
                try:
                    device = external_call(self.cli.begin_device_authorization)
                    if not self.switch_account:
                        cancellation.checkpoint()
                    skill_identity = external_call(
                        lambda: self.browser.authorize_skill_oauth(
                            device.verification_uri_complete,
                            lambda device_code=device.device_code: self.cli.finish_device_authorization(
                                device_code
                            ),
                            force_relogin=self.switch_account,
                        )
                    )
                except Exception:
                    if not self.switch_account:
                        cancellation.checkpoint()
                    raise
                if not self.switch_account:
                    cancellation.checkpoint()
                if skill_identity.user_id != self.previous_user_id:
                    break
                self.cli.logout()
                if attempt + 1 < attempts:
                    progress("仍是原账号，正在重新打开一次全新的授权窗口")
            if (
                self.switch_account
                and self.previous_user_id
                and skill_identity.user_id == self.previous_user_id
            ):
                raise RuntimeError(
                    "仍检测到原知识星球账号；请在授权页面切换到新账号后重试"
                )

        if not self.switch_account:
            cancellation.checkpoint()
        web_identity = None
        if self.group_id:
            progress("正在验证同一浏览器的星球访问权限")
            if not self.switch_account:
                cancellation.checkpoint()
            if self.force_web_relogin:
                progress("请在专用浏览器重新登录正确账号")
                web_identity = external_call(
                    lambda: self.browser.login_interactive(
                        self.group_id, force_relogin=True
                    )
                )
            else:
                try:
                    web_identity = external_call(
                        lambda: self.browser.check_login(self.group_id)
                    )
                except BrowserLoginRequired:
                    if not self.switch_account:
                        cancellation.checkpoint()
                    progress("网页登录已失效，请在专用浏览器重新登录")
                    web_identity = external_call(
                        lambda: self.browser.login_interactive(
                            self.group_id, force_relogin=False
                        )
                    )
            if not self.switch_account:
                cancellation.checkpoint()
        if self.switch_account:
            cancellation.accept_completed_critical_section()
        return UnifiedLoginResult(skill_identity, web_identity)


class TargetImportJob:
    def __init__(self, wechat: PyWeixinAdapter, names: list[str]) -> None:
        self.wechat = wechat
        self.names = tuple(names)

    def execute(
        self,
        cancellation: CancellationToken,
        progress: Callable[[str], None],
    ) -> tuple[str, ...]:
        total = len(self.names)
        for index, name in enumerate(self.names, start=1):
            cancellation.checkpoint()
            progress(f"正在验证 {index}/{total}：{name}")
            try:
                self.wechat.validate_target(name, require_group=True)
            except Exception as error:
                cancellation.checkpoint()
                raise RuntimeError(f"群“{name}”验证失败：{error}") from error
            cancellation.checkpoint()
        return self.names
