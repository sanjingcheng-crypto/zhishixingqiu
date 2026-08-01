from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..background_jobs import UnifiedLoginJob, UnifiedLoginResult
from ..browser import BrowserLoginRequired, KnowledgePlanetBrowser, WebIdentity
from ..zsxq_cli import ZsxqCli, ZsxqIdentity
from .cooperative_job import CooperativeJobThread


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


class UnifiedLoginThread(CooperativeJobThread):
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
        super().__init__(
            UnifiedLoginJob(
                browser,
                cli,
                group_id,
                force_web_relogin=force_web_relogin,
                switch_account=switch_account,
                previous_user_id=previous_user_id,
            )
        )
        self.browser = browser
        self.cli = cli
        self.group_id = group_id
        self.force_web_relogin = force_web_relogin
        self.switch_account = switch_account
        self.previous_user_id = previous_user_id
