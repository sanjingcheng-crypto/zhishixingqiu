from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..wechat import PyWeixinAdapter
from ..zsxq_cli import ZsxqCli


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
        details = None
        error: Exception | None = None
        for attempt in range(2):
            try:
                details_method = getattr(type(self.wechat), "validate_target_details", None)
                if callable(details_method):
                    details = self.wechat.validate_target_details(self.name)
                else:
                    self.wechat.validate_target(self.name, require_group=True)
                    details = None
                error = None
                break
            except Exception as current_error:
                error = current_error
                if attempt == 0 and not self.isInterruptionRequested():
                    self.msleep(300)
                    continue
                break
        if error is not None:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))
            return
        if not self.isInterruptionRequested():
            if details is not None:
                self.succeeded_details.emit(details)
            self.succeeded.emit(self.name)


class GroupImportThread(QThread):
    progress = Signal(str)
    succeeded = Signal(list)
    failed = Signal(str)

    def __init__(self, wechat: PyWeixinAdapter, names: list[str]) -> None:
        super().__init__()
        self.wechat = wechat
        self.names = list(names)

    def run(self) -> None:
        try:
            total = len(self.names)
            for index, name in enumerate(self.names, start=1):
                if self.isInterruptionRequested():
                    return
                self.progress.emit(f"正在验证 {index}/{total}：{name}")
                self.wechat.validate_target(name, require_group=True)
        except Exception as error:
            if not self.isInterruptionRequested():
                self.failed.emit(f"群“{name}”验证失败：{error}")
            return
        if not self.isInterruptionRequested():
            self.succeeded.emit(self.names)
