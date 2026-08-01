from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..background_jobs import TargetImportJob
from ..wechat import PyWeixinAdapter
from ..zsxq_cli import ZsxqCli
from .cooperative_job import CooperativeJobThread


class PlanetListThread(QThread):
    succeeded = Signal(list)
    failed = Signal(str)

    def __init__(self, cli: ZsxqCli) -> None:
        super().__init__()
        self.cli = cli

    def run(self) -> None:
        try:
            groups = self.cli.list_groups()
        except Exception as error:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))
            return
        if not self.isInterruptionRequested():
            self.succeeded.emit(groups)


class GroupValidationThread(QThread):
    succeeded = Signal(str)
    succeeded_details = Signal(object)
    failed = Signal(str)

    def __init__(self, wechat: PyWeixinAdapter, name: str) -> None:
        super().__init__()
        self.wechat = wechat
        self.name = name

    def run(self) -> None:
        try:
            details_method = getattr(type(self.wechat), "validate_target_details", None)
            if callable(details_method):
                details = self.wechat.validate_target_details(self.name)
            else:
                self.wechat.validate_target(self.name, require_group=True)
                details = None
        except Exception as error:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))
            return
        if not self.isInterruptionRequested():
            if details is not None:
                self.succeeded_details.emit(details)
            self.succeeded.emit(self.name)


class GroupImportThread(CooperativeJobThread):
    def __init__(self, wechat: PyWeixinAdapter, names: list[str]) -> None:
        super().__init__(
            TargetImportJob(wechat, names),
            success_mapper=list,
            failure_mapper=str,
        )
        self.wechat = wechat
        self.names = list(names)
